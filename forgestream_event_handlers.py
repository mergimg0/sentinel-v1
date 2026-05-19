"""ForgeStream event handlers — per-type routing and injection generation.

Extracted from daemon_forgestream_api.py (OT ID4: file size discipline).
All external text is sanitized before embedding in injections (OT S1).
"""

from __future__ import annotations

import logging

import config
from injection_helpers import sanitize_external_text, append_capped
from models import SentinelEvent, Insight

logger = logging.getLogger("sentinel")

# Which ForgeStream event types route to which Sentinel modes
EVENT_MODE_ROUTING: dict[str, list[str]] = {
    "claim":             ["insight_miner", "orange_team"],
    "requirement":       ["arch_sentinel", "insight_miner"],
    "seed":              ["idea_reactor"],
    "contradiction":     ["orange_team", "insight_miner"],
    "proof_obligation":  ["arch_sentinel"],
    "rapport_score":     ["coach"],
    "meeting_summary":   ["coach", "insight_miner"],
    "verified_finding":  ["insight_miner", "arch_sentinel"],
    "artifact":          ["arch_sentinel", "token_economist"],
    "suggestion":        ["idea_reactor", "prompt_forge"],
    "branch_point":      ["coach", "arch_sentinel"],
    "transcript":        ["arch_sentinel", "idea_reactor", "orange_team"],
}


def route_event_to_modes(state, sentinel_event: SentinelEvent, fs_type: str) -> list[str]:
    """Route a ForgeStream event to the appropriate mode event queues."""
    target_modes = EVENT_MODE_ROUTING.get(fs_type, [])
    routed_to = []
    for mode in target_modes:
        if state.queue_depth(mode) <= config.BACKPRESSURE_THRESHOLD:
            events_file = state.state_dir / "modes" / mode / "events.jsonl"
            events_file.parent.mkdir(parents=True, exist_ok=True)
            append_capped(events_file, sentinel_event.model_dump_json(), max_entries=500)
            routed_to.append(mode)
    return routed_to


def handle_claim(state, sentinel_event: SentinelEvent) -> None:
    """Handle claim events: auto-inject high-confidence claims."""
    confidence = sentinel_event.payload.get("confidence", 0)
    text = sanitize_external_text(sentinel_event.payload.get("text", ""))[:200]

    # Novelty 1: Record claim as meeting topic for causal chain tracking
    if text:
        try:
            from causal_chains import CausalChainTracker
            tracker = CausalChainTracker(state.state_dir)
            tracker.record_meeting_topic(
                claim_text=text,
                meeting_name=sentinel_event.payload.get("meeting_name", ""),
                timestamp=sentinel_event.timestamp.isoformat()
                if hasattr(sentinel_event.timestamp, "isoformat")
                else str(sentinel_event.timestamp),
            )
        except Exception:
            pass  # Best-effort

    if confidence >= 0.8 and text:
        insight = Insight(
            insight_id=f"fs-claim-{sentinel_event.event_id[:8]}",
            mode="insight_miner",
            injectable_text=(
                f"[SENTINEL:FORGESTREAM] New high-confidence claim "
                f"(conf={confidence:.0%}): {text}"
            ),
            confidence=min(0.85, confidence),
            status="pending",
        )
        state.queue_injection(insight)

    # Novelty 4: Queue claim verification for OT
    if confidence >= 0.7 and text:
        speaker_id = sentinel_event.payload.get("speaker_id", "")
        verify_insight = Insight(
            insight_id=f"fs-verify-{sentinel_event.event_id[:8]}",
            mode="orange_team",
            injectable_text=(
                f"[SENTINEL:FORGESTREAM] VERIFY CLAIM against codebase: {text}"
                + (f" (speaker: {speaker_id})" if speaker_id else "")
            ),
            confidence=0.75,
            status="pending",
        )
        state.queue_injection(verify_insight)

        # Record speaker engagement
        if speaker_id:
            try:
                from speaker_model import SpeakerAccuracyModel
                model = SpeakerAccuracyModel(state.state_dir)
                model.record_engagement(speaker_id, "claim", "")
            except Exception:
                pass


def handle_contradiction(state, sentinel_event: SentinelEvent) -> None:
    """Handle contradiction events: route to orange team."""
    text = sanitize_external_text(sentinel_event.payload.get("description", ""))[:300]
    source_conf = sentinel_event.payload.get("confidence", 0.85)
    if text:
        insight = Insight(
            insight_id=f"fs-contra-{sentinel_event.event_id[:8]}",
            mode="orange_team",
            injectable_text=(
                f"[SENTINEL:FORGESTREAM] Meeting contradiction detected: {text}"
            ),
            confidence=min(0.85, source_conf),
            status="pending",
        )
        state.queue_injection(insight)


def handle_seed(state, sentinel_event: SentinelEvent) -> None:
    """Handle seed events: initiate creative cascade via existing infrastructure."""
    text = sanitize_external_text(sentinel_event.payload.get("description", ""))[:300]
    if not text:
        return

    # Phase 3 Novelty 6: Use cascade fan-out instead of simple injection.
    # Build CascadeRequest targets for IR → OT → AS pipeline.
    cascade_id = f"cascade-seed-{sentinel_event.event_id[:8]}"

    from models import CascadeTarget
    targets = [
        CascadeTarget(
            mode="idea_reactor",
            role="creative_expansion",
            prompt_suffix="Generate a concrete, actionable expansion of this meeting seed.",
        ),
        CascadeTarget(
            mode="orange_team",
            role="security_review",
            prompt_suffix="Review this seed for security risks. Flag or approve.",
        ),
        CascadeTarget(
            mode="arch_sentinel",
            role="architecture_review",
            prompt_suffix="Check fit with existing architecture. Flag concerns.",
        ),
    ]

    # Queue cascade injections directly (same logic as /inject/cascade endpoint)
    for target in targets:
        cascade_text = (
            f"[SENTINEL:FORGESTREAM] CASCADE [{cascade_id}] role={target.role}\n\n"
            f"Meeting seed for creative follow-up: {text}"
        )
        if target.prompt_suffix:
            cascade_text += f"\n\n--- MODE-SPECIFIC TASK ({target.role}) ---\n{target.prompt_suffix}"

        insight = Insight(
            insight_id=f"{cascade_id}-{target.mode}",
            mode=target.mode,
            injectable_text=cascade_text,
            confidence=0.85,
            status="approved",
            parent_id=cascade_id,
        )
        state.queue_injection(insight)

        # Write cascade event to mode queue
        cascade_event = SentinelEvent(
            event_type="cascade_injection",
            payload={
                "cascade_id": cascade_id,
                "origin_mode": "forgestream",
                "target_mode": target.mode,
                "role": target.role,
                "insight_id": insight.insight_id,
            },
            source_system="cascade",
        )
        events_file = state.state_dir / "modes" / target.mode / "events.jsonl"
        events_file.parent.mkdir(parents=True, exist_ok=True)
        append_capped(events_file, cascade_event.model_dump_json(), max_entries=500)

    # OT E6: Log cascade initiation for abort tracking.
    # If a cascade stage is aborted (security risk), the abort event
    # routes to stale_pileup.jsonl + coach mode via the existing
    # stale pileup infrastructure. Cascade aborts are detected by
    # coach mode consuming cascade_aborted events.
    import json as _json
    cascade_log = state.state_dir / "seed_cascades.jsonl"
    append_capped(cascade_log, _json.dumps({
        "type": "cascade_initiated",
        "cascade_id": cascade_id,
        "seed_text": text[:200],
        "seed_event_id": sentinel_event.event_id,
        "timestamp": sentinel_event.timestamp.isoformat()
        if hasattr(sentinel_event.timestamp, "isoformat")
        else str(sentinel_event.timestamp),
    }), max_entries=200)

    logger.info("Seed cascade initiated: %s (3 targets)", cascade_id)


def handle_verified_finding(state, sentinel_event: SentinelEvent) -> None:
    """Handle verified finding events."""
    confidence = sentinel_event.payload.get("confidence", 0)
    text = sanitize_external_text(sentinel_event.payload.get("description", ""))[:300]
    sources = sentinel_event.payload.get("sources", [])
    if confidence >= 0.85 and text:
        insight = Insight(
            insight_id=f"fs-finding-{sentinel_event.event_id[:8]}",
            mode="insight_miner",
            injectable_text=(
                f"[SENTINEL:FORGESTREAM] Verified finding "
                f"(conf={confidence:.0%}, sources={len(sources)}): {text}"
            ),
            confidence=min(0.85, confidence),
            status="pending",
        )
        state.queue_injection(insight)


def handle_rapport_score(state, sentinel_event: SentinelEvent) -> None:
    """Handle rapport_score events: record to longitudinal store (Novelty 5)."""
    try:
        from rapport_store import RapportStore
        store = RapportStore(state.state_dir)
        store.record_rapport(
            meeting_name=sentinel_event.payload.get("meeting_name", ""),
            rapport_data=sentinel_event.payload,
            timestamp=sentinel_event.timestamp.isoformat()
            if hasattr(sentinel_event.timestamp, "isoformat")
            else str(sentinel_event.timestamp),
        )
    except Exception:
        pass  # Best-effort


# Dispatch table for event type handlers
_HANDLER_DISPATCH = {
    "claim": handle_claim,
    "contradiction": handle_contradiction,
    "seed": handle_seed,
    "rapport_score": handle_rapport_score,
    "verified_finding": handle_verified_finding,
}


def dispatch_event(state, sentinel_event: SentinelEvent, fs_type: str) -> None:
    """Dispatch event to type-specific handler if one exists."""
    handler = _HANDLER_DISPATCH.get(fs_type)
    if handler:
        handler(state, sentinel_event)
