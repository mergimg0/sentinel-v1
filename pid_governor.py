"""PID Governor — adaptive injection rate control.

Higher quality → more injection capacity.
Lower quality → fewer injections (reduce overload).
Setpoint: 0.75 quality (above average, below excellent).

SOS framing: The PID governor implements a constraint predicate
C_rate(π) ≡ injection_slots(π) ≤ pid_output(quality). By Theorem 2.11,
constraintLift(S_GRPO, C_rate) preserves convergence while dynamically
controlling the injection rate based on quality feedback.
"""
from __future__ import annotations

import json
from pathlib import Path


class InjectionPIDGovernor:
    """PID controller for injection delivery rate."""

    def __init__(self, setpoint: float = 0.75, kp: float = 3.0, ki: float = 0.3, kd: float = 1.0):
        self.setpoint = setpoint
        self.kp = kp
        self.ki = ki
        self.kd = kd
        self.integral = 0.0
        self.prev_quality = setpoint

    def compute(self, current_quality: float) -> int:
        """Compute recommended injection count. Baseline 2, range [0, 5]."""
        error = current_quality - self.setpoint
        self.integral = max(-3.0, min(3.0, self.integral + error))
        derivative = current_quality - self.prev_quality
        self.prev_quality = current_quality
        output = self.kp * error + self.ki * self.integral + self.kd * derivative
        return max(0, min(5, round(2.0 + output)))

    def to_dict(self) -> dict:
        return {"setpoint": self.setpoint, "integral": round(self.integral, 4), "prev_quality": round(self.prev_quality, 4)}

    @classmethod
    def from_dict(cls, d: dict) -> "InjectionPIDGovernor":
        gov = cls(setpoint=d.get("setpoint", 0.75))
        gov.integral = d.get("integral", 0.0)
        gov.prev_quality = d.get("prev_quality", 0.75)
        return gov

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict()))

    @classmethod
    def load(cls, path: Path) -> "InjectionPIDGovernor":
        if path.exists():
            try:
                return cls.from_dict(json.loads(path.read_text()))
            except (json.JSONDecodeError, KeyError):
                pass
        return cls()
