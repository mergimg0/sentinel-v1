"""Daemon auto-analyzers -- OT, AS, TE, IM heuristic analysis on post_tool events.

Extracted from daemon_hooks.py to keep the hot-path file under 500 lines.
Each analyzer runs on Edit/Write/Read events from non-mode terminals.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from adversarial import analyze_code_change
from heuristics import analyze_token_waste
from models import Insight
from state import StateManager

logger = logging.getLogger("sentinel")


def run_post_tool_analyzers(
    state: StateManager,
    tool_name: str,
    file_path: str,
    tool_input: dict,
    pid: str,
    event_log: Path,
) -> None:
    """Run all auto-analyzers for a post_tool event.

    Called from hook_post_tool for non-mode terminals only.
    """
    log_event = _make_log_event(event_log)

    # OT + AS: analyze Edit/Write events
    if tool_name in ("Edit", "Write") and file_path:
        try:
            content = Path(file_path).read_text()
        except Exception:
            content = ""

        # Orange Team: vulnerability analysis
        if content:
            ot_weights = state.load_sos("orange_team").weights
            ot_result = analyze_code_change(file_path, content, ot_weights)
            for finding in ot_result.injectable_findings:
                insight = Insight(
                    insight_id=f"ot-auto-{finding.rule_name}-{__import__('hashlib').md5(file_path.encode()).hexdigest()[:8]}",
                    mode="orange_team",
                    injectable_text=finding.injectable_text,
                    confidence=finding.confidence,
                    severity=finding.severity,
                    status="approved",
                )
                state.queue_injection(insight)
                log_event("auto_injection_queued", {
                    "rule": finding.rule_name,
                    "severity": finding.severity,
                    "category": finding.category,
                    "confidence": finding.confidence,
                    "file": file_path,
                    "project": pid,
                })

        # Arch Sentinel: structural analysis + file cache
        if content:
            state.update_file_cache(file_path, content)
            from arch_sentinel_heuristics import detect_large_module, detect_circular_import
            line_count = content.count("\n") + 1
            large = detect_large_module(file_path, line_count)
            if large:
                arch_insight = Insight(
                    insight_id=f"as-auto-large-{__import__('hashlib').md5(file_path.encode()).hexdigest()[:8]}",
                    mode="arch_sentinel",
                    injectable_text=large.injectable_text,
                    confidence=large.confidence,
                    status="approved",
                )
                state.queue_injection(arch_insight)
            circ = detect_circular_import(file_path, content, state.file_content_cache)
            if circ:
                circ_insight = Insight(
                    insight_id=f"as-auto-circ-{__import__('hashlib').md5(file_path.encode()).hexdigest()[:8]}",
                    mode="arch_sentinel",
                    injectable_text=circ.injectable_text,
                    confidence=circ.confidence,
                    status="approved",
                )
                state.queue_injection(circ_insight)

    # Token Economist: detect repeated file reads
    if tool_name == "Read":
        ctx = state.read_context()
        recent_tools = ctx.get("recent_tools", [])
        waste = analyze_token_waste(recent_tools)
        if waste.should_inject:
            insight = Insight(
                insight_id=f"te-auto-waste-{state._turn_count}",
                mode="token_economist",
                injectable_text=waste.injectable_text,
                confidence=waste.confidence,
                status="approved",
            )
            state.queue_injection(insight)
            log_event("auto_injection_queued", {
                "rule": "token_waste",
                "category": waste.category,
                "confidence": waste.confidence,
                "file": file_path,
                "project": pid,
            })

    # Token Economist: read storm early warning (with uniqueness filter)
    if tool_name == "Read":
        ctx = state.read_context()
        recent_tools = ctx.get("recent_tools", [])
        current_turn = state._turn_count
        turn_reads = [
            t for t in recent_tools
            if t.get("tool") == "Read" and t.get("turn") == current_turn
        ]
        read_count = len(turn_reads)
        # Uniqueness check: only flag if <50% unique files (genuine re-reads)
        read_files = [t.get("file", t.get("path", "")) for t in turn_reads]
        unique_files = len(set(f for f in read_files if f))
        unique_ratio = unique_files / max(read_count, 1)
        if read_count == 4 and unique_ratio < 0.50:  # Warn at 4 re-reads, skip productive exploration
            warning = Insight(
                insight_id=f"te-auto-readstorm-{current_turn}",
                mode="token_economist",
                injectable_text=(
                    f"[SENTINEL:TOKEN_ECONOMIST] READ STORM WARNING — {read_count} Read calls this turn. "
                    "Turns with 5+ reads average 0.27 quality vs 0.82 for 0-2 reads. "
                    "Consider: (a) use Grep to find specific content first, "
                    "(b) use offset/limit on large files, "
                    "(c) reference earlier reads instead of re-reading."
                ),
                confidence=0.92,
                status="approved",
            )
            state.queue_injection(warning)
            log_event("read_storm_warning", {
                "turn": current_turn,
                "read_count": read_count,
                "project": pid,
            })

    # Insight Miner: extraction heuristics
    from extraction import run_all as run_extraction
    try:
        events_file = state.state_dir / "modes" / "insight_miner" / "events.jsonl"
        if events_file.exists():
            recent_lines = events_file.read_text().strip().split("\n")[-30:]
            recent_events = [json.loads(line) for line in recent_lines if line.strip()]
            import hashlib as _hashlib
            extraction_results = run_extraction(recent_events)
            for r in extraction_results:
                dedup_key = r.subject if r.subject else r.injectable_text[:80]
                subject_hash = _hashlib.md5(dedup_key.encode()).hexdigest()[:8]
                ext_insight = Insight(
                    insight_id=f"im-auto-{r.pattern}-{subject_hash}",
                    mode="insight_miner",
                    injectable_text=r.injectable_text,
                    confidence=r.confidence,
                    status="approved",
                )
                state.queue_injection(ext_insight)
    except Exception:
        pass  # extraction is best-effort


def run_thinking_analyzers(
    state: StateManager,
    pid: str,
    event_log: Path,
) -> None:
    """Run thinking-block-specific extractors on recent stop events.

    Called from hook_stop immediately after route_event.
    Only runs the 5 thinking block detectors (not post_tool detectors).
    """
    from extraction import (
        detect_uncertainty,
        detect_decision_rationale,
        detect_rejected_alternative,
        detect_internal_self_correction,
        detect_thinking_loop,
    )
    import hashlib as _hashlib

    try:
        events_file = state.state_dir / "modes" / "insight_miner" / "events.jsonl"
        if not events_file.exists():
            return
        recent_lines = events_file.read_text().strip().split("\n")[-30:]
        recent_events = [json.loads(line) for line in recent_lines if line.strip()]

        detectors = [
            detect_uncertainty,
            detect_decision_rationale,
            detect_rejected_alternative,
            detect_internal_self_correction,
            detect_thinking_loop,
        ]

        for detector in detectors:
            try:
                result = detector(recent_events)
                if result is not None:
                    dedup_key = result.subject if result.subject else result.injectable_text[:80]
                    subject_hash = _hashlib.md5(dedup_key.encode()).hexdigest()[:8]
                    insight = Insight(
                        insight_id=f"im-auto-{result.pattern}-{subject_hash}",
                        mode="insight_miner",
                        injectable_text=result.injectable_text,
                        confidence=result.confidence,
                        status="approved",
                    )
                    state.queue_injection(insight)
            except Exception:
                continue
    except Exception:
        pass  # Thinking analysis is best-effort


def _make_log_event(event_log: Path):
    """Create a log_event closure for the given event log path."""
    from datetime import datetime, timezone

    def log_event(event_type: str, data: dict) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "type": event_type,
            **data,
        }
        try:
            event_log.parent.mkdir(parents=True, exist_ok=True)
            with event_log.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    return log_event
