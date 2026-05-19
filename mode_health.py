"""Mode health tracking — SOS orbit diagnostics for Sentinel.

SOS framing: Each mode is a Sacred Object System instance (Gashi 2026).
Health metrics are observables on the SOS orbit a(n) = E(δⁿ(π₀)):

  adoption_rate     — proxy for per-step improvement E(δ(π)) - E(π).
                      High = monotone improvement producing measurable gains.
                      Low = orbit approaching ceiling L in current basin.
  duplication_rate  — signal entropy for the evaluator. High duplication =
                      Var[E(ω(n))] → 0, killing variance acceleration (Thm 9.1).
                      Low duplication = high Var[E] = convergence acceleration.
  consumption_lag   — staleness of the stochastic update kernel κ (Section 7).
                      Stale kernel means orbit runs on outdated transitions.
  output_freshness  — activity of update operator δ. Inactive δ = frozen orbit.
  pending_count     — constraint pressure from C_queue. At capacity, constraint
                      lifting (Thm 2.11) rejects proposals — convergence preserved
                      but potentially valuable updates are discarded.
  injection_efficiency — acceptance rate of the keep/discard mechanism (Prop 5.9).
                      Higher efficiency = better proposal quality.

Self-correction suggestions map to SOS interventions:
  high_duplication → variance term collapsing, restore Var[E] for acceleration
  low_adoption     → orbit at basin ceiling, consider basin escape (Def 2.15)
  consumption_stall → update operator δ inactive, orbit frozen
  queue_full       → constraint C_queue active, drain or raise capacity

3-layer architecture:
1. Raw metric collection from existing telemetry
2. Health score computation (6 dimensions per mode)
3. Self-correction threshold suggestions
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import config

logger = logging.getLogger("sentinel")


class ModeHealthTracker:
    """Compute and evaluate mode terminal health metrics."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir

    # --- Layer 1: Raw Metrics ---

    def _get_deliveries(self, mode: str, n: int = 100) -> list[dict]:
        path = self.state_dir / "injection_deliveries.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    e = json.loads(line)
                    if e.get("mode") == mode:
                        entries.append(e)
                except json.JSONDecodeError:
                    continue
        return entries[-n:]

    def _get_scoring(self, n: int = 100) -> list[dict]:
        path = self.state_dir / "scoring_history.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().strip().split("\n"):
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return entries[-n:]

    def _get_cursor_ts(self, mode: str) -> str:
        path = self.state_dir / "modes" / mode / "cursor.json"
        if not path.exists():
            return ""
        try:
            return json.loads(path.read_text()).get("ts", "")
        except Exception:
            return ""

    # --- Layer 2: Health Computation (6 metrics) ---

    def compute_health(self, mode: str) -> dict:
        deliveries = self._get_deliveries(mode)
        scoring = self._get_scoring()

        # 1. Adoption rate
        adopted_ids = set()
        for s in scoring:
            for a in s.get("adopted", []):
                if a.get("mode") == mode:
                    adopted_ids.add(a.get("injection_id", a.get("insight_id", "")))
        delivered_ids = {d.get("insight_id", "") for d in deliveries}
        adoption_rate = len(adopted_ids & delivered_ids) / max(len(delivered_ids), 1)

        # 2. Duplication rate (same text prefix in deliveries)
        if not deliveries:
            duplication_rate = 0.0  # No deliveries = no duplication
        else:
            texts = [d.get("text", "")[:80] for d in deliveries]
            unique = len(set(texts))
            duplication_rate = 1.0 - (unique / len(texts))

        # 3. Consumption lag (hours since last consume)
        cursor_ts = self._get_cursor_ts(mode)
        lag_hours = 999.0
        if cursor_ts:
            try:
                last = datetime.fromisoformat(cursor_ts.replace("Z", "+00:00"))
                lag_hours = (datetime.now(timezone.utc) - last).total_seconds() / 3600
            except Exception:
                pass

        # 4. Output freshness (hours since last delivery)
        freshness_hours = 999.0
        if deliveries:
            last_delivery = deliveries[-1].get("delivered_at", "")
            if last_delivery:
                try:
                    last = datetime.fromisoformat(last_delivery.replace("Z", "+00:00"))
                    freshness_hours = (datetime.now(timezone.utc) - last).total_seconds() / 3600
                except Exception:
                    pass

        # 5. Queue depth (pending injection count for this mode)
        pending_path = self.state_dir / "pending_injections.jsonl"
        pending_count = 0
        if pending_path.exists():
            for line in pending_path.read_text().strip().split("\n"):
                if line.strip():
                    try:
                        if json.loads(line).get("mode") == mode:
                            pending_count += 1
                    except json.JSONDecodeError:
                        continue

        # 6. Injection efficiency — cascade-first for IR, direct delivery for others
        events_file = self.state_dir / "modes" / mode / "events.jsonl"
        event_count = 0
        if events_file.exists():
            event_count = sum(1 for line in events_file.read_text().strip().split("\n") if line.strip())

        if mode == "idea_reactor":
            # IR measures cascade ROI not direct delivery rate
            try:
                from state_metrics import compute_genealogy_roi
                from state import StateManager
                sm = StateManager(state_dir=self.state_dir)
                genealogy = compute_genealogy_roi(sm)
                roi = genealogy.get(mode, {}).get("roi", 0.0)
                efficiency = min(10.0, roi / 5.0)  # Normalize: 50x ROI → 10.0
            except Exception:
                efficiency = 0.0
        else:
            efficiency = (len(deliveries) / max(event_count / 10, 1)) if event_count > 0 else 0

        return {
            "mode": mode,
            "adoption_rate": round(adoption_rate, 3),
            "duplication_rate": round(duplication_rate, 3),
            "consumption_lag_hours": round(lag_hours, 1),
            "output_freshness_hours": round(freshness_hours, 1),
            "pending_count": pending_count,
            "injection_efficiency": round(efficiency, 3),
            "total_delivered": len(deliveries),
        }

    def compute_all(self) -> dict[str, dict]:
        return {mode: self.compute_health(mode) for mode in config.MODES}

    # --- Layer 3: Self-Correction Suggestions ---

    def suggest_corrections(self, health: dict[str, dict]) -> list[dict]:
        corrections = []
        for mode, m in health.items():
            if m["duplication_rate"] > 0.5:
                corrections.append({
                    "mode": mode, "type": "high_duplication",
                    "metric": m["duplication_rate"],
                    "action": f"Enable stricter dedup for {mode} (>{m['duplication_rate']:.0%} duplicates)",
                    "severity": "warn",
                })
            if m["adoption_rate"] < 0.1 and m["total_delivered"] >= 5:
                corrections.append({
                    "mode": mode, "type": "low_adoption",
                    "metric": m["adoption_rate"],
                    "action": f"Raise {mode} auto-inject threshold ({m['adoption_rate']:.0%} adoption over {m['total_delivered']} deliveries)",
                    "severity": "warn",
                })
            if m["consumption_lag_hours"] > 4.0:
                corrections.append({
                    "mode": mode, "type": "consumption_stall",
                    "metric": m["consumption_lag_hours"],
                    "action": f"{mode} hasn't consumed for {m['consumption_lag_hours']:.1f}h — terminal may be inactive",
                    "severity": "info",
                })
            if m["pending_count"] >= config.MAX_QUEUE_PER_MODE:
                corrections.append({
                    "mode": mode, "type": "queue_full",
                    "metric": m["pending_count"],
                    "action": f"{mode} queue at capacity ({m['pending_count']}/{config.MAX_QUEUE_PER_MODE})",
                    "severity": "warn",
                })
        return corrections
