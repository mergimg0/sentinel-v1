"""Causal chain tracker for cross-timescale reward propagation (Novelty 1).

Tracks: injection → code change → meeting topic chains.
Uses ADDITIVE model per OT E1/PV1: flat attribution ALWAYS runs,
chains add bonus signal (up to +0.15). Never replaces flat path.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import config
from injection_helpers import append_capped

logger = logging.getLogger("sentinel")

_FILE_REF_PATTERN = re.compile(
    r'(?:[\w./]+/)?([\w-]+\.(?:py|rs|sh|ts|js|toml|json|yaml|yml|sql|go))'
)
_KEYWORD_PATTERN = re.compile(r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b|\b\w{4,}\b')


class CausalChainTracker:
    """Track causal chains across timescales: injection → code change → meeting topic."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.chains_path = state_dir / "causal_chains.jsonl"

    def record_injection_delivery(
        self, injection_id: str, mode: str, text: str, turn: int
    ) -> None:
        """Called after injection delivery to record what was injected."""
        mentioned_files = set(_FILE_REF_PATTERN.findall(text))
        keywords = set(w.lower() for w in _KEYWORD_PATTERN.findall(text)[:20])

        entry = json.dumps({
            "type": "injection",
            "injection_id": injection_id,
            "mode": mode,
            "turn": turn,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mentioned_files": list(mentioned_files),
            "keywords": list(keywords)[:15],
            "text_hash": str(hash(text[:200])),
        })
        append_capped(self.chains_path, entry, max_entries=1000)

    def record_code_change(
        self, session_id: str, file_path: str, turn: int
    ) -> None:
        """Called from post_tool for Edit/Write events."""
        basename = Path(file_path).name if file_path else ""
        if not basename:
            return

        # Find recent injections that mentioned this file
        linked = self._find_linked_injections(basename)

        entry = json.dumps({
            "type": "code_change",
            "session_id": session_id,
            "file_path": file_path,
            "basename": basename,
            "turn": turn,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "linked_injections": linked,
        })
        append_capped(self.chains_path, entry, max_entries=1000)

    def record_meeting_topic(
        self, claim_text: str, meeting_name: str, timestamp: str
    ) -> None:
        """Called when ForgeStream claims arrive."""
        keywords = set(w.lower() for w in _KEYWORD_PATTERN.findall(claim_text)[:20])
        file_refs = set(_FILE_REF_PATTERN.findall(claim_text))

        # Match against recent code changes
        matched_changes = self._find_linked_changes(file_refs, keywords)
        # Trace back to originating injections
        matched_injections = []
        for change in matched_changes:
            matched_injections.extend(change.get("linked_injections", []))

        entry = json.dumps({
            "type": "meeting_topic",
            "claim_text": claim_text[:200],
            "meeting_name": meeting_name,
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
            "keywords": list(keywords)[:15],
            "file_refs": list(file_refs),
            "matched_changes": len(matched_changes),
            "matched_injections": list(set(matched_injections)),
        })
        append_capped(self.chains_path, entry, max_entries=1000)

    def attribute_cross_timescale(self, e_meso: float) -> list[dict]:
        """Compute causal attribution for a meeting result.

        Returns list of {injection_id, mode, chain_strength, chain_path}
        where chain_strength ∈ [0, 1].
        """
        if e_meso <= 0.5:
            return []

        entries = self._read_recent_entries()
        cutoff_hours = config.CAUSAL_CHAIN_MAX_AGE_HOURS
        cutoff_ts = datetime.now(timezone.utc).timestamp() - (cutoff_hours * 3600)

        # Collect meeting topics with matched injections
        chains = []
        for entry in entries:
            if entry.get("type") != "meeting_topic":
                continue
            try:
                entry_ts = datetime.fromisoformat(
                    entry["timestamp"].replace("Z", "+00:00")
                ).timestamp()
                if entry_ts < cutoff_ts:
                    continue
            except (ValueError, KeyError):
                continue

            for inj_id in entry.get("matched_injections", []):
                # Look up the injection to get mode
                inj_entry = self._find_injection(entries, inj_id)
                if not inj_entry:
                    continue

                # Chain strength: based on number of intermediate links
                n_changes = entry.get("matched_changes", 0)
                strength = min(1.0, 0.5 + 0.1 * n_changes)

                chains.append({
                    "injection_id": inj_id,
                    "mode": inj_entry.get("mode", ""),
                    "chain_strength": round(strength, 3),
                    "chain_path": f"injection→{n_changes}changes→topic",
                })

        # Deduplicate by injection_id, keep strongest
        seen: dict[str, dict] = {}
        for chain in chains:
            iid = chain["injection_id"]
            if iid not in seen or chain["chain_strength"] > seen[iid]["chain_strength"]:
                seen[iid] = chain

        return list(seen.values())

    def _read_recent_entries(self) -> list[dict]:
        """Read recent chain entries from JSONL."""
        if not self.chains_path.exists():
            return []
        entries = []
        for line in self.chains_path.read_text().splitlines()[-200:]:
            try:
                entries.append(json.loads(line))
            except (ValueError, json.JSONDecodeError):
                continue
        return entries

    def _find_linked_injections(self, basename: str) -> list[str]:
        """Find injection IDs that mentioned a given file."""
        linked = []
        for entry in self._read_recent_entries():
            if entry.get("type") != "injection":
                continue
            if basename in entry.get("mentioned_files", []):
                linked.append(entry.get("injection_id", ""))
        return [l for l in linked if l]

    def _find_linked_changes(
        self, file_refs: set[str], keywords: set[str]
    ) -> list[dict]:
        """Find code changes linked to file refs or keywords."""
        matches = []
        for entry in self._read_recent_entries():
            if entry.get("type") != "code_change":
                continue
            bn = entry.get("basename", "")
            if bn and bn in file_refs:
                matches.append(entry)
                continue
            # Keyword match as fallback
            if keywords:
                change_path = entry.get("file_path", "").lower()
                if any(kw in change_path for kw in keywords):
                    matches.append(entry)
        return matches[-10:]  # Cap at 10 most recent

    @staticmethod
    def _find_injection(entries: list[dict], injection_id: str) -> dict | None:
        """Find an injection entry by ID."""
        for entry in entries:
            if entry.get("type") == "injection" and entry.get("injection_id") == injection_id:
                return entry
        return None
