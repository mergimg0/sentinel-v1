"""Neural GRPO scorer via RunPod serverless endpoint.

Sends interaction batches to a RunPod endpoint that runs a classifier
returning continuous quality scores. Falls back to heuristic scoring
on failure via circuit breaker pattern (same as ForgeStream's CRQAComputeRouter).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import Interaction


@dataclass
class CircuitBreaker:
    """Circuit breaker: 3 consecutive failures → open for 5 cycles → auto-retry."""

    failure_count: int = 0
    failure_threshold: int = 3
    skip_cycles: int = 5
    cycles_skipped: int = 0
    state: str = "closed"  # closed | open | half-open

    def record_success(self) -> None:
        self.failure_count = 0
        self.state = "closed"
        self.cycles_skipped = 0

    def record_failure(self) -> None:
        self.failure_count += 1
        if self.failure_count >= self.failure_threshold:
            self.state = "open"
            self.cycles_skipped = 0

    def should_attempt(self) -> bool:
        if self.state == "closed":
            return True
        if self.state == "open":
            self.cycles_skipped += 1
            if self.cycles_skipped >= self.skip_cycles:
                self.state = "half-open"
                return True
            return False
        # half-open: allow one attempt
        return True


@dataclass
class ScorerResult:
    """Result from the neural scorer."""

    scores: list[float] = field(default_factory=list)
    source: str = "heuristic"  # "neural" | "heuristic"
    latency_ms: float = 0.0


class NeuralScorer:
    """Neural GRPO scorer with RunPod integration and circuit breaker fallback."""

    def __init__(self) -> None:
        import config
        self.endpoint = config.RUNPOD_SCORER_ENDPOINT or self._read_secret("runpod_scorer_endpoint.txt")
        self.api_key = config.RUNPOD_SCORER_API_KEY or self._read_secret("runpod_api_key.txt")
        self.circuit_breaker = CircuitBreaker()
        self.available = bool(self.endpoint and self.api_key)

    @staticmethod
    def _read_secret(filename: str) -> str:
        path = Path.home() / ".secrets" / filename
        if path.exists():
            return path.read_text().strip()
        return ""

    def score_interactions(
        self, interactions: list[Interaction], mode: str
    ) -> ScorerResult:
        """Score interactions via neural endpoint, falling back to heuristic.

        Returns ScorerResult with per-interaction scores [0.0, 1.0].
        """
        # Try neural scorer if available and circuit breaker allows
        if self.available and self.circuit_breaker.should_attempt():
            try:
                result = self._score_neural(interactions, mode)
                self.circuit_breaker.record_success()
                return result
            except Exception:
                self.circuit_breaker.record_failure()

        # Fallback: use existing response_quality from scoring.py
        return self._score_heuristic(interactions)

    def _score_neural(
        self, interactions: list[Interaction], mode: str
    ) -> ScorerResult:
        """Call RunPod endpoint for neural scoring."""
        import httpx
        import time

        payload = {
            "input": {
                "mode": mode,
                "interactions": [
                    {
                        "turn": i.turn,
                        "prompt": i.user_prompt[:500],
                        "response_quality": i.response_quality,
                        "user_correction": i.user_correction,
                        "task_completed": i.task_completed,
                        "injections": len(i.injections_delivered),
                        "adopted": len(i.insights_adopted),
                        "dismissed": len(i.insights_dismissed),
                    }
                    for i in interactions
                ],
            }
        }

        start = time.monotonic()
        resp = httpx.post(
            f"{self.endpoint}/runsync",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=10.0,
        )
        latency = (time.monotonic() - start) * 1000

        resp.raise_for_status()
        data = resp.json()

        scores = data.get("output", {}).get("scores", [])
        if not scores or len(scores) != len(interactions):
            raise ValueError(f"Expected {len(interactions)} scores, got {len(scores)}")

        return ScorerResult(scores=scores, source="neural", latency_ms=latency)

    @staticmethod
    def _score_heuristic(interactions: list[Interaction]) -> ScorerResult:
        """Fallback: use response_quality from scoring.py."""
        scores = []
        for i in interactions:
            if i.response_quality is not None:
                scores.append(i.response_quality)
            else:
                s = 0.5
                if i.task_completed:
                    s = 0.8
                if i.user_correction:
                    s = 0.2
                scores.append(s)
        return ScorerResult(scores=scores, source="heuristic", latency_ms=0.0)

    def export_training_data(
        self, interactions: list[Interaction], mode: str
    ) -> list[dict]:
        """Export labeled interaction data for training the neural scorer."""
        return [
            {
                "mode": mode,
                "turn": i.turn,
                "prompt": i.user_prompt,
                "response_quality": i.response_quality,
                "user_correction": i.user_correction,
                "task_completed": i.task_completed,
                "injections_delivered": i.injections_delivered,
                "insights_adopted": i.insights_adopted,
                "insights_dismissed": i.insights_dismissed,
                "label": i.response_quality if i.response_quality is not None else 0.5,
            }
            for i in interactions
        ]
