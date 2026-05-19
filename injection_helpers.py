"""Injection pipeline helpers — extracted from daemon_injection.py.

Pure functions for injection selection stages. Each operates on data,
not state, making them independently testable.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path

import config

logger = logging.getLogger("sentinel")


# --- External Text Sanitization (OT S1) ---

def sanitize_external_text(text: str) -> str:
    """Strip [SENTINEL:...] tags and control characters from external text.

    Prevents ForgeStream claim text from spoofing injection metadata.
    """
    text = re.sub(r'\[SENTINEL:\w+\]', '[EXTERNAL]', text)
    text = re.sub(r'[\x00-\x09\x0b-\x1f\x7f]', '', text)
    return text.strip()


# --- JSONL Rotation Helper (OT SC1) ---

def append_capped(path: Path, entry: str, max_entries: int = 500) -> None:
    """Append entry to JSONL with write-side cap."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(entry + "\n")
    if path.exists():
        lines = path.read_text().splitlines()
        if len(lines) > max_entries:
            path.write_text("\n".join(lines[-max_entries:]) + "\n")


# --- Confidence Stage ---

def confidence_stage(turn_count: int, convergence_gap: float) -> tuple[str, float]:
    """Determine confidence stage based on interaction count and convergence."""
    if turn_count < 10:
        return "cold", 0.7
    elif turn_count > 50 and convergence_gap < 0.3:
        return "converged", 1.1
    else:
        return "warming", 1.0


# --- Origin Mode Detection ---

def detect_origin_mode(text: str, delivering_mode: str = "") -> str:
    """Extract the originating mode from injection text.

    Scans ALL [SENTINEL:MODE] tags in the text. If the delivering mode
    is known, returns the FIRST tag that differs from it (the true origin).
    """
    matches = re.findall(r'\[SENTINEL:(\w+)\]', text)
    if not matches:
        return ""
    found_modes: list[str] = []
    for tag_raw in matches:
        tag = tag_raw.lower()
        for mode_name in config.MODES:
            if mode_name == tag and mode_name not in found_modes:
                found_modes.append(mode_name)
    if not found_modes:
        return ""
    if delivering_mode:
        for m in found_modes:
            if m != delivering_mode:
                return m
    return found_modes[0]


# --- Turn Theme Detection ---

_THEME_KEYWORDS = {
    "orange_team": ["security", "auth", "token", "leak", "vulnerab", "attack"],
    "arch_sentinel": ["split", "refactor", "module", "import", "depend", "architect"],
    "token_economist": ["token", "cost", "waste", "efficien", "re-read"],
    "prompt_forge": ["spec", "implement", "fix", "build", "create", "prompt"],
    "insight_miner": ["pattern", "trend", "recurring", "extract"],
    "idea_reactor": ["alternative", "creative", "what if", "instead", "explore"],
}


def detect_turn_theme(prompt: str, recent_interactions: list) -> str:
    """Detect thematic mode of the current turn."""
    recent_adopted_modes: list[str] = []
    for inter in recent_interactions[-3:]:
        for a in inter.insights_adopted:
            mode = a.get("mode", "")
            if mode:
                recent_adopted_modes.append(mode)
    if recent_adopted_modes:
        from collections import Counter
        mode_counts = Counter(recent_adopted_modes)
        dominant, count = mode_counts.most_common(1)[0]
        if count >= 2:
            return dominant

    prompt_lower = prompt.lower()
    for mode, keywords in _THEME_KEYWORDS.items():
        if any(kw in prompt_lower for kw in keywords):
            return mode
    return "mixed"


# --- Session Phase Detection ---

_PHASE_SEQUENCE = ["orientation", "planning", "implementation", "verification", "commit"]


def detect_session_phase(context: dict, turn: int) -> str:
    """Detect session phase from tool distribution and prompt keywords."""
    if turn <= 2:
        return "orientation"
    recent_tools = context.get("recent_tools", [])
    recent_prompts = context.get("recent_prompts", [])
    last_5 = [t["tool"] for t in recent_tools if t.get("turn", 0) > turn - 5]
    total = max(len(last_5), 1)
    counts: dict[str, int] = {}
    for t in last_5:
        counts[t] = counts.get(t, 0) + 1
    read_ratio = (counts.get("Read", 0) + counts.get("Grep", 0) + counts.get("Glob", 0)) / total
    edit_ratio = (counts.get("Edit", 0) + counts.get("Write", 0)) / total
    bash_ratio = counts.get("Bash", 0) / total
    last_prompt = recent_prompts[-1].get("summary", "").lower() if recent_prompts else ""
    if any(kw in last_prompt for kw in ["commit", "push", "done", "ship", "merge", "pr "]):
        return "commit"
    if bash_ratio > 0.4 and any(kw in last_prompt for kw in ["test", "check", "verify", "run", "validate"]):
        return "verification"
    if edit_ratio > 0.4:
        return "implementation"
    if any(kw in last_prompt for kw in ["plan", "approach", "should", "strategy", "how to", "design"]):
        return "planning"
    if read_ratio > 0.5:
        return "orientation"
    return "implementation"


def predict_next_phase(current: str, turns_in_phase: int) -> str:
    """Predict next phase — phases last ~5 turns on average."""
    idx = _PHASE_SEQUENCE.index(current) if current in _PHASE_SEQUENCE else 2
    if turns_in_phase >= 3 and idx < len(_PHASE_SEQUENCE) - 1:
        return _PHASE_SEQUENCE[idx + 1]
    return current


# --- Compact Summary ---

def compact_summary(text: str, insight_id: str, max_len: int = 300) -> str:
    """Create a compact delivery summary for an oversized injection."""
    lines = text.split("\n")
    tag_line = ""
    first_content = ""
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if not tag_line:
            tag_line = stripped
        elif not first_content and stripped != tag_line:
            first_content = stripped
            break

    summary = tag_line
    if first_content:
        summary += "\n" + first_content
    pointer = f"\n\n[FULL SPEC: {len(text)} chars — read via /batch_queue?insight_id={insight_id}]"

    available = max_len - len(pointer)
    if available < 50:
        available = 50
    if len(summary) > available:
        summary = summary[:available - 3] + "..."
    return summary + pointer


# --- Injection Half-Life (Relevance Decay) ---

_FILE_REF_PATTERN = re.compile(
    r'(?:[\w./]+/)?([\w-]+\.(?:py|rs|sh|ts|js|toml|json|md))(?::\d+)?'
)


def compute_injection_relevance(
    injectable_text: str,
    queued_at: str,
    files_touched: set[str],
    now: datetime | None = None,
) -> float:
    """Compute relevance decay for an injection. Returns [0.0, 1.0]."""
    if now is None:
        now = datetime.now(timezone.utc)

    try:
        queued = datetime.fromisoformat(queued_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return 1.0

    elapsed_minutes = (now - queued).total_seconds() / 60.0
    if elapsed_minutes < 0:
        return 1.0

    file_refs = set(_FILE_REF_PATTERN.findall(injectable_text))

    if not file_refs:
        base_lambda = 0.0005  # Half-life ~23 hours for abstract ideas
        return math.exp(-base_lambda * elapsed_minutes)

    touched_basenames = {f.rsplit('/', 1)[-1] if '/' in f else f for f in files_touched}
    edits = sum(1 for ref in file_refs if ref in touched_basenames)

    base_lambda = 0.001  # Half-life ~11.5 hours with no edits
    velocity_lambda = base_lambda * (1 + edits * 2)

    return math.exp(-velocity_lambda * elapsed_minutes)


def injection_type_multiplier(text: str) -> float:
    """Classify injection type for half-life adjustment."""
    text_lower = text.lower()
    if any(kw in text_lower for kw in ["read/edited", "read storm", "hot-path", "hot_path"]):
        return 0.7
    if any(kw in text_lower for kw in ["architectural", "innovation", "pattern", "concept", "prototype"]):
        return 1.5
    return 1.0


# --- Cooperative Clustering ---

def cluster_cooperatives(
    candidates: list[dict],
    interference_results: list[dict],
    state_turn: int,
) -> list[dict]:
    """Cluster cooperative candidates into compound injections."""
    if not interference_results:
        return candidates

    cooperative_edges: list[tuple[str, str]] = []
    for result in interference_results:
        for pair in result.get("pairs", []):
            if pair.get("cooperative"):
                m1, m2 = pair["modes"]
                cooperative_edges.append((m1, m2))

    if not cooperative_edges:
        return candidates

    clusters: dict[str, set[str]] = {}
    for m1, m2 in cooperative_edges:
        c1 = clusters.get(m1, {m1})
        c2 = clusters.get(m2, {m2})
        merged = c1 | c2
        for m in merged:
            clusters[m] = merged

    seen_clusters: list[frozenset[str]] = []
    for cluster in clusters.values():
        fs = frozenset(cluster)
        if fs not in seen_clusters and len(fs) > 1:
            seen_clusters.append(fs)

    if not seen_clusters:
        return candidates

    result_candidates: list[dict] = []
    clustered_modes: set[str] = set()

    for cluster in seen_clusters:
        cluster_candidates = [c for c in candidates if c["mode"] in cluster]
        if len(cluster_candidates) < 2:
            continue

        clustered_modes.update(c["mode"] for c in cluster_candidates)
        cluster_candidates.sort(key=lambda c: c.get("priority", 0), reverse=True)

        seen_modes: set[str] = set()
        compound_members: list[dict] = []
        for c in cluster_candidates:
            if c["mode"] not in seen_modes:
                compound_members.append(c)
                seen_modes.add(c["mode"])
            if len(compound_members) >= 4:
                break

        if len(compound_members) < 2:
            continue

        n_modes = len(compound_members)
        modes_str = ", ".join(c["mode"] for c in compound_members)
        header = f"[SENTINEL:COMPOUND] {n_modes}-mode convergence ({modes_str})\n\n"

        body_parts = []
        for c in compound_members:
            lines = c["text"].split("\n")
            tag = lines[0] if lines else ""
            content = "\n".join(l for l in lines[1:] if l.strip())[:300]
            body_parts.append(f"{tag}\n{content}")

        compound_text = header + "\n\n---\n\n".join(body_parts)

        convergence_bonus = 1.0 + 0.15 * (n_modes - 1)
        max_priority = max(c.get("priority", 0) for c in compound_members)
        min_relevance = min(c.get("relevance", 1.0) for c in compound_members)

        compound = {
            "text": compound_text,
            "mode": compound_members[0]["mode"],
            "confidence": max(c["confidence"] for c in compound_members),
            "priority": max_priority * convergence_bonus * min_relevance,
            "curated": True,
            "insight_id": f"compound-{'-'.join(c['mode'][:3] for c in compound_members)}-{state_turn}",
            "compound": True,
            "compound_members": [c.get("insight_id", "") for c in compound_members],
            "compound_modes": [c["mode"] for c in compound_members],
            "origin_mode": compound_members[0].get("origin_mode", compound_members[0]["mode"]),
            "relevance": min_relevance,
        }
        result_candidates.append(compound)

    for c in candidates:
        if c["mode"] not in clustered_modes:
            result_candidates.append(c)

    return result_candidates
