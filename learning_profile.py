"""Learning profile CRUD + spaced repetition engine.

Tracks learner progress, concept mastery, corrections, and learning style.
Used by the Sentinel Learning Mode to personalize teaching and schedule reviews.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def load_profile(project_state: Path) -> dict:
    """Load the learning profile from disk."""
    profile_path = project_state / "learning" / "profile.json"
    if profile_path.exists():
        return json.loads(profile_path.read_text())
    return {}


def save_profile(project_state: Path, profile: dict) -> None:
    """Save the learning profile to disk."""
    profile_path = project_state / "learning" / "profile.json"
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = profile_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(profile, indent=2))
    tmp.rename(profile_path)


def update_concept(project_state: Path, concept_name: str,
                   confidence_delta: float = 0.0,
                   was_corrected: bool = False,
                   connections: list[str] | None = None,
                   module: str | None = None,
                   phase: int | None = None) -> None:
    """Update a concept in the learning profile."""
    profile = load_profile(project_state)
    graph = profile.get("concept_graph", {})

    node = graph.get(concept_name, {
        "name": concept_name,
        "confidence": 0.0,
        "last_seen": None,
        "times_reviewed": 0,
        "times_corrected": 0,
        "connections": [],
        "module": None,
        "interview_phase": None,
        "next_review_turn": None,
    })

    node["last_seen"] = datetime.now().isoformat()
    node["times_reviewed"] = node.get("times_reviewed", 0) + 1
    node["confidence"] = max(0.0, min(1.0, node.get("confidence", 0.0) + confidence_delta))

    if was_corrected:
        node["times_corrected"] = node.get("times_corrected", 0) + 1
        node["confidence"] = max(0.0, node["confidence"] - 0.1)

    if connections:
        existing = set(node.get("connections", []))
        existing.update(connections)
        node["connections"] = list(existing)

    if module:
        node["module"] = module
    if phase:
        node["interview_phase"] = phase

    # Schedule next review via spaced repetition
    current_turn = profile.get("total_turns", 0)
    node["next_review_turn"] = calculate_review_turn(
        current_turn, node["confidence"], node.get("times_corrected", 0)
    )

    graph[concept_name] = node
    profile["concept_graph"] = graph
    save_profile(project_state, profile)


def calculate_review_turn(current_turn: int, confidence: float, corrections: int) -> int:
    """Spaced repetition: calculate when to review this concept.

    Modified Leitner system:
    - Low confidence (< 0.3): review in 5 turns
    - Medium confidence (0.3-0.6): review in 10 turns
    - High confidence (0.6-0.8): review in 20 turns
    - Very high (> 0.8): review in 40 turns
    - Recent corrections shorten the interval by 50%
    """
    if confidence < 0.3:
        interval = 5
    elif confidence < 0.6:
        interval = 10
    elif confidence < 0.8:
        interval = 20
    else:
        interval = 40

    if corrections > 0:
        interval = max(3, interval // 2)

    return current_turn + interval


def get_review_due(project_state: Path, current_turn: int) -> list[dict]:
    """Get concepts due for spaced repetition review."""
    profile = load_profile(project_state)
    graph = profile.get("concept_graph", {})
    due = []
    for name, node in graph.items():
        review_turn = node.get("next_review_turn")
        if review_turn and current_turn >= review_turn:
            due.append(node)
    due.sort(key=lambda n: n.get("confidence", 0.0))
    return due


def increment_turn(project_state: Path) -> int:
    """Increment the turn counter and return new total."""
    profile = load_profile(project_state)
    profile["total_turns"] = profile.get("total_turns", 0) + 1
    profile["current_session_turn"] = profile.get("current_session_turn", 0) + 1
    save_profile(project_state, profile)
    return profile["total_turns"]
