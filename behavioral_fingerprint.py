"""Behavioral instrumentation v1 — telemetry-only.

Reads ~/.claude/state/sentinel/event_log.jsonl and computes per-session
behavioral fingerprints, then flags sessions whose features deviate ≥ N
standard deviations from the rolling population baseline.

Until ``COLD_START_THRESHOLD`` distinct sessions exist in the log, output
is observation-only — `DeviationReport.cold_start=True` and no caller
should auto-inject. This is intentional: a fingerprint with no baseline
to compare against is meaningless.

Features (extracted from the current event_log schema):
    - prompt_count          : total user_prompt events
    - avg_prompt_length     : mean prompt char count
    - prompt_length_cv      : coefficient of variation (stdev / mean)
    - read_storm_count      : sum of read_count across read_storm_warning
    - correction_rate       : corrections / scoring events
    - injection_load        : injection chars / prompt count

Attribution model (v1 limitation): not every event type carries a
``session_id``. We scan events in timestamp order; when a ``user_prompt``
arrives with session_id S, S becomes the "current session" for that
``project``. Subsequent project-tagged events without their own session_id
are attributed to the project's current session until a new user_prompt
overrides. In multi-terminal scenarios this can mis-attribute events to
the wrong session — acceptable for v1, fixable when daemon hooks emit
session_id on every event.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import config

DEFAULT_EVENT_LOG = config.STATE_DIR / "event_log.jsonl"

# Cold start: minimum number of distinct sessions before deviation reports
# can fire. Below this threshold, baseline statistics are unreliable.
COLD_START_THRESHOLD = 30

# Rolling-window size for baseline statistics.
BASELINE_WINDOW = 60

# Z-score magnitude that flags a feature as deviant.
DEVIATION_SIGMA = 2.0


# --- Data model -------------------------------------------------------------

@dataclass
class SessionFingerprint:
    session_id: str
    project: Optional[str] = None
    prompt_count: int = 0
    total_prompt_chars: int = 0
    prompt_lengths: list[int] = field(default_factory=list)
    read_storm_count: int = 0
    correction_count: int = 0
    scoring_event_count: int = 0
    injection_chars: int = 0
    first_ts: Optional[str] = None
    last_ts: Optional[str] = None

    @property
    def avg_prompt_length(self) -> float:
        return self.total_prompt_chars / max(self.prompt_count, 1)

    @property
    def prompt_length_cv(self) -> float:
        """Coefficient of variation of prompt lengths within the session."""
        n = len(self.prompt_lengths)
        if n < 2:
            return 0.0
        mean = sum(self.prompt_lengths) / n
        if mean <= 0:
            return 0.0
        var = sum((x - mean) ** 2 for x in self.prompt_lengths) / n
        return math.sqrt(var) / mean

    @property
    def correction_rate(self) -> float:
        return self.correction_count / max(self.scoring_event_count, 1)

    @property
    def injection_load(self) -> float:
        return self.injection_chars / max(self.prompt_count, 1)

    def to_features(self) -> dict[str, float]:
        return {
            "prompt_count": float(self.prompt_count),
            "avg_prompt_length": self.avg_prompt_length,
            "prompt_length_cv": self.prompt_length_cv,
            "read_storm_count": float(self.read_storm_count),
            "correction_rate": self.correction_rate,
            "injection_load": self.injection_load,
        }


@dataclass
class DeviationReport:
    session_id: str
    features: dict[str, float]
    zscores: dict[str, float]
    flagged_features: list[str]
    cold_start: bool
    baseline_size: int

    @property
    def has_deviation(self) -> bool:
        return not self.cold_start and bool(self.flagged_features)

    def telemetry_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "cold_start": self.cold_start,
            "baseline_size": self.baseline_size,
            "features": self.features,
            "zscores": self.zscores,
            "flagged_features": self.flagged_features,
            "has_deviation": self.has_deviation,
        }


# --- Fingerprinting ---------------------------------------------------------

# Events that DEFINE a session-current pointer (always carry session_id).
_SESSION_DEFINING = {"user_prompt", "explicit_adopt", "explicit_dismiss"}


def fingerprint_sessions(events: Iterable[dict]) -> dict[str, SessionFingerprint]:
    """Walk an event stream and produce per-session fingerprints.

    Events are processed in the order received. Caller is responsible for
    sorting by timestamp if order matters.
    """
    sessions: dict[str, SessionFingerprint] = {}
    current_session_for_project: dict[str, str] = {}

    for ev in events:
        t = ev.get("type", "")
        sid = ev.get("session_id")
        proj = ev.get("project")

        # Establish session attribution for this event.
        if sid:
            if proj:
                current_session_for_project[proj] = sid
        elif t in _SESSION_DEFINING:
            # Session-defining event missing session_id — skip, can't attribute.
            continue
        elif proj and proj in current_session_for_project:
            sid = current_session_for_project[proj]
        else:
            # No session context — skip.
            continue

        fp = sessions.setdefault(sid, SessionFingerprint(session_id=sid, project=proj))
        ts = ev.get("ts")
        if ts and fp.first_ts is None:
            fp.first_ts = ts
        if ts:
            fp.last_ts = ts

        if t == "user_prompt":
            fp.prompt_count += 1
            length = int(ev.get("prompt_length", 0) or 0)
            fp.total_prompt_chars += length
            fp.prompt_lengths.append(length)
        elif t == "read_storm_warning":
            fp.read_storm_count += int(ev.get("read_count", 1) or 1)
        elif t == "scoring":
            fp.scoring_event_count += 1
            if ev.get("user_correction"):
                fp.correction_count += 1
        elif t == "injection_delivered":
            fp.injection_chars += int(ev.get("total_chars", 0) or 0)

    return sessions


def load_events(log_path: Path = DEFAULT_EVENT_LOG) -> list[dict]:
    """Read event_log.jsonl into a list. Empty list if missing or unreadable."""
    if not log_path.exists():
        return []
    out: list[dict] = []
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return out


# --- Baseline + deviation ---------------------------------------------------

def compute_baseline(
    fingerprints: list[SessionFingerprint],
    *,
    window: int = BASELINE_WINDOW,
) -> dict[str, tuple[float, float]]:
    """Compute (mean, stdev) per feature across the last `window` fingerprints.

    Returns {} if fewer than 2 sessions are available — stdev is undefined.
    """
    recent = fingerprints[-window:] if len(fingerprints) > window else fingerprints
    if len(recent) < 2:
        return {}
    feature_values: dict[str, list[float]] = defaultdict(list)
    for fp in recent:
        for k, v in fp.to_features().items():
            feature_values[k].append(v)
    result: dict[str, tuple[float, float]] = {}
    for k, vals in feature_values.items():
        n = len(vals)
        mean = sum(vals) / n
        var = sum((x - mean) ** 2 for x in vals) / n
        result[k] = (mean, math.sqrt(var))
    return result


def compute_deviation(
    target: SessionFingerprint,
    baseline: dict[str, tuple[float, float]],
    *,
    sigma: float = DEVIATION_SIGMA,
    cold_start: bool = False,
) -> DeviationReport:
    """Compute per-feature Z-score and flag features ≥ `sigma` away."""
    features = target.to_features()
    zscores: dict[str, float] = {}
    flagged: list[str] = []
    for k, v in features.items():
        if k not in baseline:
            zscores[k] = 0.0
            continue
        mean, stdev = baseline[k]
        if stdev <= 0:
            zscores[k] = 0.0
            continue
        z = (v - mean) / stdev
        zscores[k] = z
        if abs(z) >= sigma:
            flagged.append(k)
    return DeviationReport(
        session_id=target.session_id,
        features=features,
        zscores=zscores,
        flagged_features=flagged,
        cold_start=cold_start,
        baseline_size=len(baseline),
    )


# --- Top-level convenience --------------------------------------------------

def analyze_event_log(
    log_path: Path = DEFAULT_EVENT_LOG,
    *,
    target_session: Optional[str] = None,
    sigma: float = DEVIATION_SIGMA,
) -> Optional[DeviationReport]:
    """Read the event log, fingerprint sessions, deviation-check `target_session`.

    If ``target_session`` is None, uses the most-recently-seen session.
    Returns None when the log is missing or yields zero sessions.
    """
    events = load_events(log_path)
    if not events:
        return None
    # Sort defensively — file order is usually chronological but we don't assume.
    events.sort(key=lambda e: e.get("ts", ""))
    sessions_map = fingerprint_sessions(events)
    if not sessions_map:
        return None

    sessions_list = list(sessions_map.values())
    sessions_list.sort(key=lambda fp: fp.last_ts or "")

    cold = len(sessions_list) < COLD_START_THRESHOLD

    if target_session is None:
        target = sessions_list[-1]
    else:
        target_fp = sessions_map.get(target_session)
        if target_fp is None:
            return None
        target = target_fp

    baseline_pool = [fp for fp in sessions_list if fp.session_id != target.session_id]
    baseline = compute_baseline(baseline_pool)
    return compute_deviation(target, baseline, sigma=sigma, cold_start=cold)


# --- CLI --------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="behavioral_fingerprint")
    p.add_argument(
        "--log", default=str(DEFAULT_EVENT_LOG),
        help="Path to event_log.jsonl",
    )
    p.add_argument("--session", help="Target session_id (default: most recent)")
    p.add_argument("--sigma", type=float, default=DEVIATION_SIGMA,
                   help=f"Deviation threshold (default {DEVIATION_SIGMA})")
    p.add_argument("--json", action="store_true", help="Emit JSON only")
    args = p.parse_args(argv)

    report = analyze_event_log(
        Path(args.log),
        target_session=args.session,
        sigma=args.sigma,
    )
    if report is None:
        print("No data: event log missing or empty.")
        return 1
    if args.json:
        print(json.dumps(report.telemetry_dict(), indent=2))
        return 0

    print(f"Session: {report.session_id}")
    print(f"Cold start: {report.cold_start} (baseline size={report.baseline_size})")
    for k, v in report.features.items():
        z = report.zscores.get(k, 0.0)
        marker = " *FLAG*" if k in report.flagged_features else ""
        print(f"  {k:24} value={v:10.3f}  z={z:+6.2f}{marker}")
    if report.has_deviation:
        print(f"\n>> Flagged features: {', '.join(report.flagged_features)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
