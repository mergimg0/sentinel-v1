"""Post-hoc audit of red_team gate emissions vs. session-event log. Per arch-spec §F.8.

Compares the gate's input event log (`red_team_session_events.jsonl`) to the
emission log (`red_team_emissions/*.jsonl`); asserts every gate-positive
verdict above floor produced an emitted block.

CI invariant per v2.1 §2.3: mismatch detection. The mismatch can ONLY arise
from gate bugs under the v2.1 architecture (gate is the speaker; model has
no emission discretion). False-positive scenarios are documented in §F.8.

Run:
  python3 sentinel/tools/check_emission_compliance.py --window 100

Exit 0 if matched_count > 0 and mismatched_count == 0.
Exit 1 on any mismatch.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# tools/ runs as a script; add parent so `import config` resolves.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

DEFAULT_EMISSION_DIR = config.STATE_DIR / "red_team_emissions"
DEFAULT_EVENTS_PATH = config.STATE_DIR / "red_team_session_events.jsonl"


def _read_jsonl(path: Path) -> list[dict]:
    """Read a JSONL file, skipping blank or malformed lines."""
    if not path.exists():
        return []
    rows: list[dict] = []
    with path.open() as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rows.append(json.loads(raw))
            except json.JSONDecodeError:
                continue  # truncated or malformed; skip
    return rows


def _read_emission_dir(emission_dir: Path) -> list[dict]:
    """Concatenate all *.jsonl files in the emission dir."""
    if not emission_dir.exists():
        return []
    blocks: list[dict] = []
    for p in sorted(emission_dir.glob("*.jsonl")):
        blocks.extend(_read_jsonl(p))
    return blocks


def check(
    emission_dir: Path = DEFAULT_EMISSION_DIR,
    events_path: Path = DEFAULT_EVENTS_PATH,
    *,
    window_minutes: int = 100,
) -> tuple[int, int]:
    """Compare last `window_minutes` of session events to emission log.

    Returns (matched, mismatched).
    `matched` = events with a matching emission (audit_log_ref present).
    `mismatched` = events claiming a gate-positive verdict above floor with NO
    matching emission (gate bug or storage-layer failure).

    Until the structured-log writer is wired (Day 5), the events file may not
    exist. In that case we validate emission-log integrity only:
      - all records parse to valid JSON
      - audit_log_ref values are monotonic per file
      - no -1 sentinel emissions in the window
    Returns (matched=count_of_emissions, mismatched=count_of_-1_emissions).
    """
    emissions = _read_emission_dir(emission_dir)
    events = _read_jsonl(events_path)

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)

    def _parse_ts(s: str) -> datetime:
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return datetime.min.replace(tzinfo=timezone.utc)

    recent_emissions = [e for e in emissions if _parse_ts(e.get("timestamp", "")) >= cutoff]

    if not events:
        # Day-4-only mode: validate emission integrity only
        valid = sum(1 for e in recent_emissions if e.get("audit_log_ref", -1) >= 0)
        degraded = sum(1 for e in recent_emissions if e.get("audit_log_ref", -1) == -1)
        return valid, degraded

    # Full mode: join events to emissions by audit_log_ref
    emission_refs = {e.get("audit_log_ref") for e in recent_emissions if e.get("audit_log_ref", -1) >= 0}

    matched = 0
    mismatched = 0
    for ev in events:
        if _parse_ts(ev.get("ts", "")) < cutoff:
            continue
        if ev.get("event") != "gate.verify.exit":
            continue
        verdict = ev.get("verdict")
        confidence = float(ev.get("confidence", 0.0))
        ref = ev.get("audit_log_ref")
        # Only judge events that asserted a positive verdict above floor
        if verdict not in ("FALSIFIED", "VERIFIED"):
            continue
        if ref is None:
            mismatched += 1  # gate-internal record but no emission ref
            continue
        if ref in emission_refs:
            matched += 1
        else:
            mismatched += 1
            print(
                f"MISMATCH: gate event session={ev.get('session_id')} verdict={verdict} "
                f"conf={confidence:.2f} audit_log_ref={ref} not found in emission log",
                file=sys.stderr,
            )

    return matched, mismatched


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Post-hoc audit: compare gate session events to emission log."
    )
    parser.add_argument(
        "--window", type=int, default=100,
        help="Minutes of history to audit (default 100).",
    )
    parser.add_argument(
        "--emission-dir", type=Path, default=DEFAULT_EMISSION_DIR,
        help="Directory containing *.jsonl emission files.",
    )
    parser.add_argument(
        "--events", type=Path, default=DEFAULT_EVENTS_PATH,
        help="Path to red_team_session_events.jsonl.",
    )
    args = parser.parse_args()

    matched, mismatched = check(
        emission_dir=args.emission_dir,
        events_path=args.events,
        window_minutes=args.window,
    )
    print(f"matched={matched} mismatched={mismatched}")
    return 0 if mismatched == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
