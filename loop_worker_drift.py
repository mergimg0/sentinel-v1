"""Loop Worker drift detectors (D1-D5) per SPEC_LOOP_WORKER_MODE.md §C.

Heuristics first; LLM judgement is v1+. Each detector is deterministic and
takes a mission contract + recent project events; D3 additionally needs a
RedTeamGate (called in-process per Spec Amendment A1.2 — full verify() path,
NOT verify_goal_alignment which can't emit CLAIM-FALSIFIED).

Public surface:
  - run_drift_report(project_id, mission, project_dir, gate=None) -> dict
    with 60-second cache via mtime check on drift_state.json.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from loop_worker_state import MissionContract

logger = logging.getLogger("sentinel.loop_worker.drift")

CACHE_TTL_SECONDS = 60.0
RECENT_EVENT_LIMIT = 200
STAGNATION_WINDOW = 5
STALE_CHECKPOINT_AFTER = timedelta(minutes=30)


# ---------------------------------------------------------------------------
# Tokenization helpers
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_PATH_RE = re.compile(r"[\w./_\-]+\.[A-Za-z]{1,5}\b")


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "")]


def _make_trigrams(tokens: list[str]) -> set[tuple[str, str, str]]:
    return {(tokens[i], tokens[i + 1], tokens[i + 2]) for i in range(len(tokens) - 2)}


def _extract_paths(text: str) -> list[str]:
    return _PATH_RE.findall(text or "")


# ---------------------------------------------------------------------------
# Event reading
# ---------------------------------------------------------------------------


_TEXT_KEYS = (
    "prompt", "user_prompt", "response", "response_preview",
    "assistant_response", "tool_output_summary", "text", "content",
)


def _normalize_event(raw: dict) -> dict:
    """Normalize across the two on-disk formats.

    Production format (daemon_hooks.log_event in event_log.jsonl):
        {"ts": ISO, "type": "<name>", ...payload spread at top level}
    Legacy / state.route_event format:
        {"event_id": ..., "event_type": "<name>", "payload": {...}, ...}

    Returns: {event_type, event_id, payload (dict), session_id, raw}
    """
    if "event_type" in raw:
        event_type = raw.get("event_type", "")
        payload = raw.get("payload", {})
        if not isinstance(payload, dict):
            payload = {}
        return {
            "event_type": event_type,
            "event_id": raw.get("event_id"),
            "session_id": raw.get("session_id"),
            "payload": payload,
        }
    # Production format: type at top level, payload spread inline
    spread = {k: v for k, v in raw.items() if k not in ("ts", "type")}
    return {
        "event_type": raw.get("type", ""),
        "event_id": spread.get("event_id"),
        "session_id": spread.get("session_id"),
        "payload": spread,
    }


def _event_log_paths(project_dir: Path) -> list[Path]:
    """Both sources Loop Worker drift reads in production:

    1. ``event_log.jsonl`` — cross-mode stream. ``daemon_hooks.log_event`` writes
       admin/lifecycle records here (assistant_response, mode_stop,
       loop_worker:checkpoint, file_path_rejected, etc.).
    2. ``modes/loop_worker/events.jsonl`` — per-mode hook queue. ``state.route_event``
       fans tool/prompt/stop events out to every mode in ``config.ALL_MODES``.
       D1 SCOPE_DRIFT (post_tool tool events) and D2 NON_GOAL_TOUCH
       (user_prompt) only land here in real sessions; if drift read only
       event_log.jsonl, both detectors would silently miss live activity.
    """
    return [
        project_dir / "event_log.jsonl",
        project_dir / "modes" / "loop_worker" / "events.jsonl",
    ]


def _read_events(project_dir: Path, limit: int = RECENT_EVENT_LIMIT) -> list[dict]:
    rows: list[dict] = []
    for log_path in _event_log_paths(project_dir):
        if not log_path.exists():
            continue
        with log_path.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(_normalize_event(json.loads(line)))
                except json.JSONDecodeError:
                    continue
    # Stable order doesn't matter for set-based detectors (D1, D2, D3); the
    # window-based detector (D5) operates on the tail. Per-source ordering is
    # preserved within each file. Cap the merged stream to avoid reading
    # unbounded backlogs in long-running projects.
    return rows[-limit:]


def _event_text(event: dict) -> str:
    """Best-effort flatten of an event's textual content for substring/3-gram match.
    Operates on a normalized event dict (see _normalize_event)."""
    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    for k in _TEXT_KEYS:
        v = payload.get(k)
        if isinstance(v, str):
            parts.append(v)
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        for v in tool_input.values():
            if isinstance(v, str):
                parts.append(v)
    return " ".join(parts)


# ---------------------------------------------------------------------------
# D1 — SCOPE_DRIFT
# ---------------------------------------------------------------------------


def d1_scope_drift(mission: MissionContract, events: list[dict]) -> Optional[dict]:
    """Files edited in recent post_tool events whose paths fall outside the
    project paths implied by acceptance_criteria + current_phase.

    Heuristic: extract candidate paths from criteria; an edit is in-scope if
    its path matches OR is a child/parent of any criterion-implied path.
    """
    in_scope_paths: set[str] = set()
    for criterion in mission.acceptance_criteria:
        for p in _extract_paths(criterion):
            in_scope_paths.add(p.strip("/"))
    for p in _extract_paths(mission.current_phase):
        in_scope_paths.add(p.strip("/"))

    out_of_scope_edits: list[dict] = []
    for event in events:
        if event.get("event_type") not in ("post_tool", "pre_tool"):
            continue
        payload = event.get("payload", {})
        tool_name = payload.get("tool_name", "")
        if tool_name not in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
            continue
        tool_input = payload.get("tool_input", {})
        edited_path = tool_input.get("file_path", "") if isinstance(tool_input, dict) else ""
        if not edited_path:
            continue
        edited_normalized = edited_path.strip("/")
        in_scope = False
        for in_scope_path in in_scope_paths:
            if not in_scope_path:
                continue
            if (
                edited_normalized == in_scope_path
                or edited_normalized.endswith("/" + in_scope_path)
                or edited_normalized.startswith(in_scope_path + "/")
                or edited_normalized.endswith(Path(in_scope_path).name)
            ):
                in_scope = True
                break
        if not in_scope:
            out_of_scope_edits.append(
                {"event_id": event.get("event_id"), "file_path": edited_path}
            )
    if not out_of_scope_edits:
        return None
    return {
        "type": "SCOPE_DRIFT",
        "confidence": 0.85,
        "evidence": {
            "in_scope_paths": sorted(in_scope_paths),
            "out_of_scope_edits": out_of_scope_edits[:10],
        },
    }


# ---------------------------------------------------------------------------
# D2 — NON_GOAL_TOUCH
# ---------------------------------------------------------------------------


def d2_non_goal_touch(mission: MissionContract, events: list[dict]) -> Optional[dict]:
    """3-gram literal overlap between recent prompts/tool inputs and any
    entry in mission.non_goals. Mirrors red_team_gate.verify_goal_alignment
    tokenization (red_team_gate.py:353)."""
    if not mission.non_goals:
        return None

    # Build the set of 3-grams from each non_goal.
    non_goal_trigrams: list[tuple[str, set[tuple[str, str, str]]]] = []
    for ng in mission.non_goals:
        tokens = _tokenize(ng)
        if len(tokens) < 3:
            continue
        non_goal_trigrams.append((ng, _make_trigrams(tokens)))
    if not non_goal_trigrams:
        return None

    matches: list[dict] = []
    for event in events:
        text = _event_text(event)
        if not text:
            continue
        text_trigrams = _make_trigrams(_tokenize(text))
        if not text_trigrams:
            continue
        for ng_text, ng_grams in non_goal_trigrams:
            shared = text_trigrams & ng_grams
            if shared:
                matches.append({
                    "event_id": event.get("event_id"),
                    "non_goal": ng_text,
                    "shared_trigrams": [" ".join(g) for g in list(shared)[:5]],
                })
    if not matches:
        return None
    return {
        "type": "NON_GOAL_TOUCH",
        "confidence": 0.95,
        "evidence": {"matches": matches[:10]},
    }


# ---------------------------------------------------------------------------
# D3 — UNVERIFIED_CLAIM (per A1.2 — full RedTeamGate.verify path)
# ---------------------------------------------------------------------------


async def d3_unverified_claim(
    mission: MissionContract,
    events: list[dict],
    gate: Any,
    project_id: str,
) -> tuple[Optional[dict], str]:
    """Extract assertion-shaped sentences from assistant turns; verify each
    via the full RedTeamGate.verify() pipeline. Trigger on CLAIM-FALSIFIED
    or CLAIM-PROVISIONAL blocks (per A0.5). Per A1.2: verify_goal_alignment
    is NOT suitable here — it cannot emit CLAIM-FALSIFIED.
    """
    if gate is None:
        return None, "skipped:gate_unavailable"
    from red_team_extractor import extract_assertions_independent  # noqa: E402
    from red_team_models import GateRequest  # noqa: E402

    BLOCKING_TYPES = ("CLAIM-FALSIFIED", "CLAIM-PROVISIONAL")
    findings: list[dict] = []
    assertions_seen = 0
    assertions_verified = 0

    for event in events[-20:]:  # only the most-recent assistant outputs
        if event.get("event_type") not in (
            "assistant_response", "stop", "post_tool",
        ):
            continue
        text = _event_text(event)
        if not text:
            continue
        assertions = extract_assertions_independent(text, cap=5)
        if not assertions:
            continue
        for assertion in assertions:
            assertions_seen += 1
            try:
                response = await gate.verify(
                    session=None,
                    request=GateRequest(
                        session_id=event.get("session_id") or f"loop-worker-{uuid.uuid4().hex[:8]}",
                        project_id=project_id or "global",
                        candidate_text=assertion.assertion_text,
                        source_speaker="assistant",
                        invocation_context="in_project",
                    ),
                )
            except Exception as exc:
                logger.debug(
                    "D3 gate.verify failed; skipping assertion: %s", exc, exc_info=True,
                )
                continue
            assertions_verified += 1
            for block in response.blocks:
                if block.block_type in BLOCKING_TYPES:
                    findings.append({
                        "event_id": event.get("event_id"),
                        "assertion": assertion.assertion_text,
                        "block_type": block.block_type,
                        "block_confidence": block.confidence,
                    })
                    break  # one finding per assertion is enough

    if not findings:
        if assertions_seen == 0:
            return None, "ok"
        if assertions_verified == assertions_seen:
            return None, f"ok:{assertions_verified}/{assertions_seen}_assertions"
        return None, f"partial:{assertions_verified}/{assertions_seen}_assertions"
    # Inherit the highest individual block confidence as the alert confidence.
    max_conf = max(f["block_confidence"] for f in findings)
    status = (
        f"ok:{assertions_verified}/{assertions_seen}_assertions"
        if assertions_verified == assertions_seen
        else f"partial:{assertions_verified}/{assertions_seen}_assertions"
    )
    return {
        "type": "UNVERIFIED_CLAIM",
        "confidence": max(max_conf, 0.85),
        "evidence": {"findings": findings[:10]},
    }, status


# ---------------------------------------------------------------------------
# D4 — STALE_CHECKPOINT
# ---------------------------------------------------------------------------


def d4_stale_checkpoint(mission: MissionContract) -> Optional[dict]:
    if mission.last_checkpoint_at is None:
        return {
            "type": "STALE_CHECKPOINT",
            "confidence": 0.80,
            "evidence": {"reason": "no_checkpoint_emitted_yet"},
        }
    try:
        last = datetime.fromisoformat(mission.last_checkpoint_at)
    except ValueError:
        return {
            "type": "STALE_CHECKPOINT",
            "confidence": 0.80,
            "evidence": {"reason": "checkpoint_timestamp_unparseable",
                         "last_checkpoint_at": mission.last_checkpoint_at},
        }
    now = datetime.now(timezone.utc)
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    age = now - last
    if age > STALE_CHECKPOINT_AFTER:
        return {
            "type": "STALE_CHECKPOINT",
            "confidence": 0.80,
            "evidence": {
                "last_checkpoint_at": mission.last_checkpoint_at,
                "age_seconds": int(age.total_seconds()),
                "threshold_seconds": int(STALE_CHECKPOINT_AFTER.total_seconds()),
            },
        }
    return None


# ---------------------------------------------------------------------------
# D5 — STAGNATION
# ---------------------------------------------------------------------------


_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "these", "those", "have",
    "from", "into", "your", "about", "when", "their", "implement", "implements",
    "using", "should", "would", "could", "will", "must", "must", "make", "made",
})


def _criterion_keywords(criteria: list[str]) -> set[str]:
    out: set[str] = set()
    for c in criteria:
        for tok in _tokenize(c):
            if len(tok) >= 4 and tok not in _STOPWORDS:
                out.add(tok)
    return out


def d5_stagnation(mission: MissionContract, events: list[dict]) -> Optional[dict]:
    keywords = _criterion_keywords(mission.acceptance_criteria)
    if not keywords:
        return None
    recent = events[-STAGNATION_WINDOW:]
    if len(recent) < STAGNATION_WINDOW:
        return None
    matched = 0
    for event in recent:
        text = _event_text(event).lower()
        if any(kw in text for kw in keywords):
            matched += 1
    if matched == 0:
        return {
            "type": "STAGNATION",
            "confidence": 0.85,
            "evidence": {
                "window_size": STAGNATION_WINDOW,
                "matched": matched,
                "criterion_keywords_sample": sorted(list(keywords))[:10],
            },
        }
    return None


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


async def compute_drift_report(
    project_id: str,
    mission: MissionContract,
    project_dir: Path,
    gate: Any = None,
) -> dict:
    events = _read_events(project_dir)
    alerts: list[dict] = []
    for fn in (d1_scope_drift, d2_non_goal_touch):
        result = fn(mission, events)
        if result:
            alerts.append(result)
    d3_result, d3_coverage = await d3_unverified_claim(mission, events, gate, project_id)
    if d3_result:
        alerts.append(d3_result)
    d4_result = d4_stale_checkpoint(mission)
    if d4_result:
        alerts.append(d4_result)
    d5_result = d5_stagnation(mission, events)
    if d5_result:
        alerts.append(d5_result)
    return {
        "project_id": project_id,
        "mission_version": mission.mission_version,
        "drift_alerts": alerts,
        "detector_coverage": {
            "d1": "ok",
            "d2": "ok",
            "d3": d3_coverage,
            "d4": "ok",
            "d5": "ok",
        },
        "computed_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


def _cache_path(project_dir: Path) -> Path:
    return project_dir / "loop_worker" / "drift_state.json"


def _source_files(project_dir: Path) -> list[Path]:
    """Files whose mtime invalidates the drift cache when newer than the cache.

    Listed because drift state depends on each one in some detector path:
      - event_log.jsonl, modes/loop_worker/events.jsonl: D1, D2, D3, D5
      - mission.json: D4 (last_checkpoint_at), and as the version anchor
      - checkpoints.jsonl: D4 freshness via mission stamp + cross-cycle flow
    """
    return [
        *_event_log_paths(project_dir),
        project_dir / "loop_worker" / "mission.json",
        project_dir / "loop_worker" / "checkpoints.jsonl",
    ]


def _max_source_mtime(project_dir: Path) -> float:
    latest = 0.0
    for p in _source_files(project_dir):
        try:
            mt = p.stat().st_mtime
        except OSError:
            continue
        if mt > latest:
            latest = mt
    return latest


def _read_cache(project_dir: Path, mission_version: int) -> Optional[dict]:
    """Return cached report iff:
      - cache exists and is < CACHE_TTL_SECONDS old (TTL safety net), AND
      - cache mission_version matches current mission_version, AND
      - no source file has been touched since the cache was written
        (event_log, per-mode queue, mission.json, checkpoints.jsonl).

    Without the source-mtime check, a mission update or a fresh post_tool
    event would be invisible for up to 60s. Cache exists to amortize cost
    when nothing has changed; it must yield to real activity immediately.
    """
    p = _cache_path(project_dir)
    if not p.exists():
        return None
    try:
        cache_mtime = p.stat().st_mtime
        if (time.time() - cache_mtime) > CACHE_TTL_SECONDS:
            return None
        if _max_source_mtime(project_dir) > cache_mtime:
            return None
        with p.open() as f:
            cached = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if cached.get("mission_version") != mission_version:
        return None
    return cached


def _write_cache(project_dir: Path, report: dict) -> None:
    cache = _cache_path(project_dir)
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".json.tmp")
    with tmp.open("w") as f:
        json.dump(report, f)
    tmp.replace(cache)


async def run_drift_report(
    project_id: str,
    mission: MissionContract,
    project_dir: Path,
    gate: Any = None,
) -> dict:
    cached = _read_cache(project_dir, mission.mission_version)
    if cached is not None:
        return cached
    report = await compute_drift_report(project_id, mission, project_dir, gate)
    _write_cache(project_dir, report)
    return report


__all__ = [
    "CACHE_TTL_SECONDS",
    "RECENT_EVENT_LIMIT",
    "STAGNATION_WINDOW",
    "STALE_CHECKPOINT_AFTER",
    "compute_drift_report",
    "d1_scope_drift",
    "d2_non_goal_touch",
    "d3_unverified_claim",
    "d4_stale_checkpoint",
    "d5_stagnation",
    "run_drift_report",
]
