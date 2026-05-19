"""Pure metric computations over StateManager data.

All functions take a StateManager as first argument and perform read-only
computations. No state mutations. Extracted from state.py to keep core
state management lean (~680 lines vs 914).
"""
from __future__ import annotations

import json
import re as _re
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from state import StateManager

import config


def detect_stale_consensus(
    state: "StateManager",
    min_entries: int = 3,
    min_modes: int = 2,
    sim_threshold: float = 0.20,
) -> list[dict]:
    """Scan stale pileup for cross-mode consensus — independent convergence on the same theme.

    Finds clusters of 3+ stale entries from 2+ different modes with high content
    similarity. Excludes pipeline duplicates (entries sharing a parent_id ancestor).
    Returns consensus clusters sorted by strength (entries x modes x max_confidence).
    """
    entries = state.read_stale_pileup()
    if len(entries) < min_entries:
        return []

    _STOP = frozenset({'the','a','an','is','it','to','in','on','for','and','or','of','this',
                       'that','be','with','as','at','by','from','sentinel','injection','mode',
                       'should','could','will','can','not','but','are','has','was','were','been',
                       'auto','inject','prompt','forge','orange','team','insight','miner',
                       'idea','reactor','arch','token','economist'})

    def _tokenize(text: str) -> dict[str, float]:
        words = _re.findall(r'[\w./:_-]+', text.lower())
        words = [w for w in words if w not in _STOP and len(w) > 3]
        c: dict[str, float] = {}
        for w in words:
            weight = 3.0 if ('.' in w or '/' in w or '_' in w) else 1.0
            c[w] = c.get(w, 0.0) + weight
        return c

    def _similarity(c1: dict[str, float], c2: dict[str, float]) -> float:
        if not c1 or not c2:
            return 0.0
        common = set(c1) & set(c2)
        inter = sum(min(c1[k], c2[k]) for k in common)
        union = sum(c1.values()) + sum(c2.values()) - inter
        return inter / union if union > 0 else 0.0

    def _shares_ancestry(e1: dict, e2: dict) -> bool:
        """True if entries share a parent_id lineage (pipeline, not convergence)."""
        p1 = e1.get("parent_id", "")
        p2 = e2.get("parent_id", "")
        id1 = e1.get("insight_id", "")
        id2 = e2.get("insight_id", "")
        if p1 and (p1 == id2 or p1 == p2):
            return True
        if p2 and p2 == id1:
            return True
        # Heuristic: strip mode prefix and compare suffixes
        s1 = _re.sub(r'^(ir|pf|ot|im|as|te)-', '', id1)
        s2 = _re.sub(r'^(ir|pf|ot|im|as|te)-', '', id2)
        if s1 and s1 == s2:
            return True
        return False

    # Build token vectors
    vecs = []
    for e in entries:
        text = e.get("injectable_text", "")
        vecs.append({"entry": e, "tokens": _tokenize(text)})

    # Union-find clustering on cross-mode, non-pipeline similar pairs
    parent = list(range(len(vecs)))
    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    for i in range(len(vecs)):
        for j in range(i + 1, len(vecs)):
            ei, ej = vecs[i]["entry"], vecs[j]["entry"]
            if ei.get("mode") == ej.get("mode"):
                continue
            if _shares_ancestry(ei, ej):
                continue
            sim = _similarity(vecs[i]["tokens"], vecs[j]["tokens"])
            if sim >= sim_threshold:
                union(i, j)

    # Collect clusters
    clusters_map: dict[int, list[int]] = defaultdict(list)
    for i in range(len(vecs)):
        clusters_map[find(i)].append(i)

    results = []
    for members in clusters_map.values():
        modes = set(vecs[m]["entry"].get("mode", "") for m in members)
        if len(members) >= min_entries and len(modes) >= min_modes:
            member_entries = [vecs[m]["entry"] for m in members]
            max_conf = max(e.get("confidence", 0) for e in member_entries)
            strength = len(members) * len(modes) * max_conf
            results.append({
                "entries": [
                    {"insight_id": e.get("insight_id", ""), "mode": e.get("mode", ""), "confidence": e.get("confidence", 0)}
                    for e in member_entries
                ],
                "modes": sorted(modes),
                "count": len(members),
                "mode_count": len(modes),
                "max_confidence": max_conf,
                "strength": round(strength, 2),
            })

    results.sort(key=lambda c: -c["strength"])
    return results


def compute_genealogy_roi(state: "StateManager") -> dict[str, dict]:
    """Compute per-mode genealogy ROI from origin_mode chains.

    ROI = downstream_chars / own_chars.
    Uses delivery receipts + stale pileup as data sources.
    Modes that originate ideas adopted through other modes have high ROI.

    Returns: {mode: {own_chars, own_deliveries, offspring_chars, offspring_count, roi}}
    """
    deliveries = state.read_injection_deliveries(n=500)
    stale = state.read_stale_pileup()

    mode_own_chars: dict[str, int] = {}
    mode_own_count: dict[str, int] = {}
    mode_offspring_chars: dict[str, int] = {}
    mode_offspring_count: dict[str, int] = {}

    for d in deliveries:
        mode = d.get("mode", "")
        origin = d.get("origin_mode", "")
        chars = len(d.get("text", ""))

        if mode:
            mode_own_chars[mode] = mode_own_chars.get(mode, 0) + chars
            mode_own_count[mode] = mode_own_count.get(mode, 0) + 1

        if origin and origin != mode:
            mode_offspring_chars[origin] = mode_offspring_chars.get(origin, 0) + chars
            mode_offspring_count[origin] = mode_offspring_count.get(origin, 0) + 1

    # Also count offspring from stale pileup (ideas that spawned but expired)
    for s in stale:
        origin = s.get("origin_mode", "")
        mode = s.get("mode", "")
        if origin and origin != mode:
            chars = len(s.get("injectable_text", s.get("text", "")))
            mode_offspring_chars[origin] = mode_offspring_chars.get(origin, 0) + chars
            mode_offspring_count[origin] = mode_offspring_count.get(origin, 0) + 1

    # Content-similarity attribution: credit IM when IR findings overlap IM learnings
    # Only matches against genuine learnings (entry_type="learning"), not noise
    # Stopwords excluded to prevent false attribution from common words
    _STOPWORDS = {"the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
                  "have", "has", "had", "do", "does", "did", "will", "would", "could",
                  "should", "may", "might", "shall", "can", "to", "of", "in", "for",
                  "on", "with", "at", "by", "from", "as", "into", "through", "and",
                  "but", "or", "not", "no", "this", "that", "it", "its", "all", "any"}

    def _word_overlap_roi(a: str, b: str) -> float:
        words_a = set(a.lower().split()) - _STOPWORDS
        words_b = set(b.lower().split()) - _STOPWORDS
        if len(words_a) < 3 or len(words_b) < 3:
            return 0.0  # Too few content words for meaningful comparison
        return len(words_a & words_b) / max(len(words_a), len(words_b))

    try:
        im_entries = state.read_context_library("insight_miner")
        im_learnings = {e.content for e in im_entries if e.entry_type == "learning"}
        if im_learnings:
            all_items = list(deliveries) + list(stale)
            for item in all_items:
                item_mode = item.get("mode", "")
                item_origin = item.get("origin_mode", "")
                # Only attribute if IR delivered it and no origin_mode already set
                if item_mode == "idea_reactor" and not item_origin:
                    text = item.get("text", item.get("injectable_text", ""))
                    for im_text in im_learnings:
                        if _word_overlap_roi(text, im_text) > 0.6:
                            chars = len(text)
                            mode_offspring_chars["insight_miner"] = mode_offspring_chars.get("insight_miner", 0) + chars
                            mode_offspring_count["insight_miner"] = mode_offspring_count.get("insight_miner", 0) + 1
                            break
    except Exception:
        pass  # Content-similarity attribution is best-effort

    result: dict[str, dict] = {}
    for mode in config.MODES:
        own_c = mode_own_chars.get(mode, 0)
        own_n = mode_own_count.get(mode, 0)
        off_c = mode_offspring_chars.get(mode, 0)
        off_n = mode_offspring_count.get(mode, 0)

        roi = off_c / own_c if own_c > 0 else (50.0 if off_c > 0 else 0.0)

        result[mode] = {
            "own_chars": own_c,
            "own_deliveries": own_n,
            "offspring_chars": off_c,
            "offspring_count": off_n,
            "roi": round(min(roi, 50.0), 2),
        }

    return result


def compute_mode_snr(state: "StateManager", mode: str, window_turns: int = 20) -> float:
    """Compute signal-to-noise ratio for a mode's event consumption.

    SNR = events_in_window_that_preceded_injections / total_events_in_window.
    """
    deliveries = state.read_injection_deliveries(n=50, mode=mode)
    if not deliveries:
        return 0.5

    delivery_turns = {d.get("turn", 0) for d in deliveries}

    events_file = state.state_dir / "modes" / mode / "events.jsonl"
    if not events_file.exists():
        return 0.5

    total_events = 0
    useful_events = 0
    try:
        lines = events_file.read_text().strip().split("\n")[-config.SNR_WINDOW_EVENTS:]
        for line in lines:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                total_events += 1
                event_turn = event.get("payload", {}).get("turn", 0)
                if event_turn and any(abs(event_turn - dt) <= 5 for dt in delivery_turns):
                    useful_events += 1
            except json.JSONDecodeError:
                continue
    except Exception:
        return 0.5

    return useful_events / max(total_events, 1)


def compute_injection_efficiency(state: "StateManager", mode: str, window: int = 50) -> float:
    """Compute chars delivered per adoption for a mode. Lower = more efficient.

    Returns 0.0 if no deliveries, float('inf') if delivered but never adopted.
    """
    deliveries = state.read_injection_deliveries(n=window, mode=mode)
    total_chars = sum(len(d.get("text", "")) for d in deliveries)
    if total_chars == 0:
        return 0.0
    # Count adoptions from event log — include both explicit and implicit adoptions
    # Implicit adoptions (Edit/Write heuristic) are weaker signals: 0.3x weight vs explicit
    events = state.read_recent_events(n=200, event_types=["explicit_adopt", "implicit_adoption"])
    IMPLICIT_DISCOUNT = 0.3
    adopt_count = sum(
        (1.0 if e.get("event_type") == "explicit_adopt" else IMPLICIT_DISCOUNT)
        for e in events
        if e.get("mode") == mode
    )
    if adopt_count == 0:
        return float('inf')
    return total_chars / adopt_count


def compute_session_token_estimate(state: "StateManager") -> int:
    """Estimate total session tokens from event log prompt/response lengths."""
    events = state.read_recent_events(n=1000, event_types=["user_prompt", "assistant_response"])
    total = 0
    for e in events:
        total += e.get("prompt_length", 0)
        total += e.get("response_length", 0)
    # Rough: 1 token ~ 4 chars
    return total // 4
