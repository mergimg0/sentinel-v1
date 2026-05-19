"""Meeting prep engine — unresolved topic tracking and prep injection generation (Novelty 3).

Reads meeting history and claim events to identify unresolved topics,
predict likely discussion areas, and generate pre-meeting injections.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import config
from injection_helpers import sanitize_external_text
from models import Insight

logger = logging.getLogger("sentinel")


class MeetingPrepEngine:
    """Track unresolved topics and generate meeting prep injections."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.meetings_path = state_dir / "forgestream_meetings.jsonl"

    def extract_unresolved_topics(self, n_meetings: int = 5) -> list[dict]:
        """Identify claims raised but never verified or contradicted.

        A claim is "unresolved" if:
        1. It appeared in a meeting (forgestream event type "claim")
        2. No subsequent "verified_finding" references similar content
        3. No "contradiction" was detected for it
        """
        claims = self._read_recent_claims(n_meetings)
        findings = self._read_recent_findings()
        contradictions = self._read_recent_contradictions()

        verified_keywords = set()
        for f in findings:
            verified_keywords.update(
                w.lower() for w in f.get("text", "").split() if len(w) > 4
            )
        for c in contradictions:
            verified_keywords.update(
                w.lower() for w in c.get("text", "").split() if len(w) > 4
            )

        unresolved = []
        for claim in claims:
            claim_words = set(
                w.lower() for w in claim.get("text", "").split() if len(w) > 4
            )
            overlap = claim_words & verified_keywords
            if len(overlap) < 2:  # Less than 2 shared keywords = unresolved
                age_hours = 0.0
                try:
                    ts = datetime.fromisoformat(
                        claim.get("timestamp", "").replace("Z", "+00:00")
                    )
                    age_hours = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
                except (ValueError, TypeError):
                    pass
                unresolved.append({
                    "text": claim["text"],
                    "meeting_name": claim.get("meeting_name", ""),
                    "confidence": claim.get("confidence", 0.5),
                    "age_hours": round(age_hours, 1),
                })

        return unresolved[:20]

    def predict_topics(self) -> list[dict]:
        """Predict likely meeting topics from recent activity.

        Sources:
        1. Unresolved claims from recent meetings
        2. GRPO weight shifts (active areas)
        3. Git changes (Novelty 7A)
        """
        predictions = []

        # Source 1: Unresolved topics
        unresolved = self.extract_unresolved_topics(n_meetings=5)
        for u in unresolved[:3]:
            predictions.append({
                "predicted_topic": u["text"][:100],
                "confidence": 0.6,
                "evidence_sources": ["unresolved_claim"],
            })

        # Source 2: GRPO weight shifts
        for mode in config.MODES:
            try:
                sos_path = self.state_dir / "modes" / mode / "sos.json"
                if sos_path.exists():
                    sos = json.loads(sos_path.read_text())
                    orbit = sos.get("orbit", [])
                    if len(orbit) >= 3:
                        recent = orbit[-3:]
                        if recent[-1] - recent[0] > 0.1:
                            predictions.append({
                                "predicted_topic": f"{mode} area is rapidly evolving (orbit delta: {recent[-1]-recent[0]:.2f})",
                                "confidence": 0.5,
                                "evidence_sources": ["grpo_shift"],
                            })
            except Exception:
                continue

        # Source 3: Git changes (Novelty 7A)
        git_topics = self.predict_topics_from_git(hours=24)
        predictions.extend(git_topics[:2])

        return predictions[:5]

    def predict_topics_from_git(self, hours: int = 24) -> list[dict]:
        """Extract likely discussion topics from recent git activity (Novelty 7A)."""
        import subprocess
        import re

        predictions = []
        registry = config.load_registry_validated()  # OT S2

        for project_path in registry:
            try:
                result = subprocess.run(
                    ["git", "--no-pager", "log", f"--since={hours}h",
                     "--stat", "--format=%s"],
                    cwd=project_path, capture_output=True, text=True, timeout=10,
                    env={**__import__("os").environ, "GIT_TERMINAL_PROMPT": "0"},
                )
                if result.returncode != 0 or not result.stdout.strip():
                    continue

                # Extract commit messages and changed files
                lines = result.stdout.strip().split("\n")
                commit_msgs = [l for l in lines if l.strip() and "|" not in l
                               and not l.strip().startswith("files changed")]
                changed_files = re.findall(r'^\s+(\S+)\s+\|', result.stdout, re.MULTILINE)

                if commit_msgs:
                    topic = commit_msgs[0][:80]
                    predictions.append({
                        "predicted_topic": f"[Git] {topic}",
                        "confidence": 0.55,
                        "evidence_sources": ["git_activity"],
                        "git_evidence": {
                            "commits": len(commit_msgs),
                            "files_changed": changed_files[:5],
                        },
                    })
            except (subprocess.TimeoutExpired, Exception):
                continue

        return predictions

    def generate_prep_injection(self) -> Insight | None:
        """Generate a meeting prep injection if topics are available."""
        unresolved = self.extract_unresolved_topics(n_meetings=5)
        predictions = self.predict_topics()

        if not unresolved and not predictions:
            return None

        parts = ["[SENTINEL:MEETING_PREP] Predicted topics for next meeting:\n"]

        for i, u in enumerate(unresolved[:3], 1):
            age_str = f"{u['age_hours']:.0f}h ago" if u["age_hours"] > 0 else "recent"
            parts.append(
                f"{i}. [Unresolved] {u['text'][:80]} "
                f"(from {u['meeting_name'] or 'unknown'}, {age_str})"
            )

        for p in predictions[:2]:
            parts.append(f"- [Prediction] {p['predicted_topic'][:80]}")

        return Insight(
            insight_id="meeting-prep-auto",
            mode="coach",
            injectable_text="\n".join(parts),
            confidence=0.75,
            status="pending",
        )

    def _read_recent_claims(self, n_meetings: int) -> list[dict]:
        """Read claim events from mode event logs."""
        claims = []
        events_dir = self.state_dir / "modes"
        if not events_dir.exists():
            return claims

        for mode_dir in events_dir.iterdir():
            events_file = mode_dir / "events.jsonl"
            if not events_file.exists():
                continue
            for line in events_file.read_text().splitlines()[-100:]:
                try:
                    event = json.loads(line)
                    payload = event.get("payload", {})
                    if payload.get("forgestream_type") == "claim":
                        claims.append({
                            "text": sanitize_external_text(payload.get("text", ""))[:200],
                            "confidence": payload.get("confidence", 0.5),
                            "meeting_name": payload.get("meeting_name", ""),
                            "timestamp": event.get("timestamp", ""),
                        })
                except (ValueError, json.JSONDecodeError):
                    continue

        return claims[-n_meetings * 10:]  # ~10 claims per meeting estimate

    def _read_recent_findings(self) -> list[dict]:
        """Read verified_finding events."""
        return self._read_events_by_type("verified_finding")

    def _read_recent_contradictions(self) -> list[dict]:
        """Read contradiction events."""
        return self._read_events_by_type("contradiction")

    def _read_events_by_type(self, fs_type: str) -> list[dict]:
        events = []
        events_dir = self.state_dir / "modes"
        if not events_dir.exists():
            return events
        for mode_dir in events_dir.iterdir():
            events_file = mode_dir / "events.jsonl"
            if not events_file.exists():
                continue
            for line in events_file.read_text().splitlines()[-100:]:
                try:
                    event = json.loads(line)
                    payload = event.get("payload", {})
                    if payload.get("forgestream_type") == fs_type:
                        events.append({
                            "text": payload.get("description", payload.get("text", "")),
                            "timestamp": event.get("timestamp", ""),
                        })
                except (ValueError, json.JSONDecodeError):
                    continue
        return events
