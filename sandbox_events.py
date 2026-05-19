"""Sandbox observability — structured event logging for GRPO feedback.

Tracks sandbox operations and prediction accuracy (simulation fidelity).
Integration: wraps simulate_grpo/simulate_injection to emit events.
The actual_delta field is backfilled by scoring pipeline 3 turns after promotion.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class SandboxEvent:
    """Logged for every sandbox operation — GRPO-observable."""
    event_type: str          # "create" | "simulate_grpo" | "simulate_injection" | "interference" | "triage" | "promote" | "destroy"
    sandbox_name: str
    mode: str = ""
    project: str = ""
    predicted_delta: float = 0.0
    actual_delta: float | None = None
    prediction_error: float | None = None
    duration_ms: float = 0.0
    ts: str = ""


class SandboxEventLog:
    """Append-only log for sandbox prediction accuracy tracking."""

    def __init__(self, state_dir: Path):
        self.path = state_dir / "sandbox_events.jsonl"

    def record(self, event: SandboxEvent) -> None:
        event.ts = datetime.now(timezone.utc).isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(asdict(event)) + "\n")

    def backfill_actual(self, sandbox_name: str, actual_delta: float) -> None:
        """Backfill actual_delta for a previously predicted event."""
        if not self.path.exists():
            return
        lines = self.path.read_text().strip().split("\n")
        updated = False
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("sandbox_name") == sandbox_name and entry.get("actual_delta") is None:
                    entry["actual_delta"] = actual_delta
                    entry["prediction_error"] = abs(entry.get("predicted_delta", 0) - actual_delta)
                    lines[i] = json.dumps(entry)
                    updated = True
                    break
            except json.JSONDecodeError:
                continue
        if updated:
            self.path.write_text("\n".join(lines) + "\n")

    def compute_prediction_accuracy(self, n: int = 50) -> dict:
        """Simulation fidelity = Pearson correlation(predicted, actual) over last N events."""
        if not self.path.exists():
            return {"fidelity": 0.0, "samples": 0}
        entries = []
        for line in self.path.read_text().strip().split("\n"):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
                if e.get("actual_delta") is not None:
                    entries.append(e)
            except json.JSONDecodeError:
                continue
        recent = entries[-n:]
        if len(recent) < 5:
            return {"fidelity": 0.0, "samples": len(recent)}
        predicted = [e["predicted_delta"] for e in recent]
        actual = [e["actual_delta"] for e in recent]
        n_samples = len(predicted)
        mean_p = sum(predicted) / n_samples
        mean_a = sum(actual) / n_samples
        cov = sum((p - mean_p) * (a - mean_a) for p, a in zip(predicted, actual))
        var_p = sum((p - mean_p) ** 2 for p in predicted)
        var_a = sum((a - mean_a) ** 2 for a in actual)
        denom = (var_p * var_a) ** 0.5
        fidelity = cov / denom if denom > 0 else 0.0
        return {"fidelity": round(fidelity, 4), "samples": n_samples}
