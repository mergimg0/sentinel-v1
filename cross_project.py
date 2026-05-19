"""Cross-project transfer learning — Level 6.

Compares GRPO weight profiles across registered projects and transfers
learned patterns where cross-project correlation is high. Enables
auto-seeding for new projects from collective knowledge.

Transfer criteria: Pearson correlation > 0.7 across 2+ projects.
Transfer method: weighted blend at low confidence (0.2-0.3).
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import config
from grpo import normalize_weights
from state import StateManager

logger = logging.getLogger("sentinel")

TRANSFER_CORRELATION_THRESHOLD = 0.7
AUTO_SEED_CONFIDENCE = 0.2


class CrossProjectTransfer:
    """Compare weight profiles across projects and transfer learned patterns."""

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = state_dir or config.STATE_DIR
        self.projects_dir = self.state_dir / "projects"

    def list_projects(self) -> list[str]:
        """Return project IDs that have meaningful GRPO data (iteration > 5)."""
        if not self.projects_dir.exists():
            return []
        projects = []
        for pdir in self.projects_dir.iterdir():
            if not pdir.is_dir():
                continue
            # Check if any mode has >5 iterations
            for mode in config.MODES:
                sos_path = pdir / "modes" / mode / "sos_state.json"
                if sos_path.exists():
                    try:
                        sos = json.loads(sos_path.read_text())
                        if sos.get("iteration", 0) > 5:
                            projects.append(pdir.name)
                            break
                    except (json.JSONDecodeError, KeyError):
                        continue
        return projects

    def load_weights(self, project_id: str) -> dict[str, dict[str, float]]:
        """Return {mode: {weight_name: value}} for a project."""
        result = {}
        pdir = self.projects_dir / project_id
        if not pdir.exists():
            return result
        for mode in config.MODES:
            sos_path = pdir / "modes" / mode / "sos_state.json"
            if sos_path.exists():
                try:
                    sos = json.loads(sos_path.read_text())
                    result[mode] = sos.get("weights", {})
                except (json.JSONDecodeError, KeyError):
                    continue
        return result

    def load_forgestream_weights(self, project_id: str) -> dict[str, dict[str, float]]:
        """Return ForgeStream weight spaces for a project.

        Discovers ForgeStream data dirs from the project's registered path
        and loads the latest weights from each space.

        Returns {space_name: {weight_name: value}} where space_name is one of:
        evaluator, rapport, config, prompt.
        """
        result: dict[str, dict[str, float]] = {}

        # Find the project path from registry
        registry = config.load_registry()
        project_path = None
        for path in registry:
            if config.project_id(path) == project_id:
                project_path = path
                break
        if not project_path:
            return result

        data_dir = Path(project_path) / "data"
        if not data_dir.exists():
            return result

        # Find ForgeStream data dir (data/ itself or a subdirectory)
        fs_dir = None
        for candidate in [data_dir] + [d for d in data_dir.iterdir() if d.is_dir()]:
            if (candidate / "weights_history.json").exists():
                fs_dir = candidate
                break
        if not fs_dir:
            return result

        # Evaluator weights from weights_history.json
        wh_path = fs_dir / "weights_history.json"
        if wh_path.exists():
            try:
                history = json.loads(wh_path.read_text())
                if isinstance(history, list) and history:
                    latest = history[-1]
                    weights = latest.get("weights", {}) if isinstance(latest, dict) else {}
                    # Filter to known evaluator keys
                    evaluator_keys = {"knowledge", "verification", "scaffold", "uptake", "engagement"}
                    filtered = {k: float(v) for k, v in weights.items() if k in evaluator_keys and isinstance(v, (int, float))}
                    if filtered:
                        result["evaluator"] = filtered
            except (json.JSONDecodeError, ValueError):
                pass

        # Rapport weights
        rw_path = fs_dir / "rapport_weights.json"
        if rw_path.exists():
            try:
                data = json.loads(rw_path.read_text())
                rapport_keys = {"attentiveness", "positivity", "coordination", "symmetry"}
                filtered = {k: float(v) for k, v in data.items() if k in rapport_keys and isinstance(v, (int, float))}
                if filtered:
                    result["rapport"] = filtered
            except (json.JSONDecodeError, ValueError):
                pass

        # Config overrides
        co_path = fs_dir / "config_overrides.json"
        if co_path.exists():
            try:
                data = json.loads(co_path.read_text())
                config_keys = {"spawn_cooldown_seconds", "scaffold_timeout_minutes", "max_concurrent_research",
                               "max_concurrent_scaffold", "emotion_stride_seconds", "emotion_window_seconds"}
                filtered = {k: float(v) for k, v in data.items() if k in config_keys and isinstance(v, (int, float))}
                if filtered:
                    result["config"] = filtered
            except (json.JSONDecodeError, ValueError):
                pass

        # Prompt params
        pp_path = fs_dir / "prompt_params.json"
        if pp_path.exists():
            try:
                data = json.loads(pp_path.read_text())
                prompt_keys = {"extraction_granularity", "tone_sensitivity", "context_injection_minutes"}
                filtered = {k: float(v) for k, v in data.items() if k in prompt_keys and isinstance(v, (int, float))}
                if filtered:
                    result["prompt"] = filtered
            except (json.JSONDecodeError, ValueError):
                pass

        return result

    def compare_profiles(self, project_ids: list[str]) -> dict[str, dict[str, float]]:
        """Per mode, per weight: compute correlation across projects.

        Returns {mode: {weight: correlation}}.
        With only 2 projects, uses absolute difference instead of Pearson.
        """
        if len(project_ids) < 2:
            return {}

        all_weights = {pid: self.load_weights(pid) for pid in project_ids}
        result: dict[str, dict[str, float]] = {}

        for mode in config.MODES:
            mode_data: dict[str, list[float]] = {}
            for pid in project_ids:
                weights = all_weights.get(pid, {}).get(mode, {})
                for k, v in weights.items():
                    if k not in mode_data:
                        mode_data[k] = []
                    mode_data[k].append(v)

            result[mode] = {}
            for weight_name, values in mode_data.items():
                if len(values) < 2:
                    result[mode][weight_name] = 0.0
                    continue

                if len(values) == 2:
                    # With 2 points: use similarity (1 - normalized_diff)
                    diff = abs(values[0] - values[1])
                    result[mode][weight_name] = max(0.0, 1.0 - diff * 5)
                else:
                    # With 3+ points: Pearson correlation
                    result[mode][weight_name] = self._pearson(values)

        return result

    def compare_forgestream_profiles(self, project_ids: list[str]) -> dict[str, dict[str, float]]:
        """Compare ForgeStream weight spaces across projects.

        Returns {space: {weight: correlation}} analogous to compare_profiles().
        """
        if len(project_ids) < 2:
            return {}

        all_weights = {pid: self.load_forgestream_weights(pid) for pid in project_ids}
        result: dict[str, dict[str, float]] = {}

        # Get union of all spaces
        spaces: set[str] = set()
        for pid_weights in all_weights.values():
            spaces.update(pid_weights.keys())

        for space in spaces:
            space_data: dict[str, list[float]] = {}
            for pid in project_ids:
                weights = all_weights.get(pid, {}).get(space, {})
                for k, v in weights.items():
                    if k not in space_data:
                        space_data[k] = []
                    space_data[k].append(v)

            result[space] = {}
            for weight_name, values in space_data.items():
                if len(values) < 2:
                    result[space][weight_name] = 0.0
                    continue
                if len(values) == 2:
                    diff = abs(values[0] - values[1])
                    result[space][weight_name] = max(0.0, 1.0 - diff * 5)
                else:
                    result[space][weight_name] = self._pearson(values)

        return result

    def detect_transferable(self) -> list[dict]:
        """Identify categories with cross-project correlation > threshold."""
        project_ids = self.list_projects()
        if len(project_ids) < 2:
            return []

        correlations = self.compare_profiles(project_ids)
        transferable = []

        for mode, weights in correlations.items():
            for weight_name, corr in weights.items():
                if corr > TRANSFER_CORRELATION_THRESHOLD:
                    transferable.append({
                        "mode": mode,
                        "weight": weight_name,
                        "correlation": round(corr, 4),
                        "source_projects": project_ids,
                    })

        # ForgeStream weight spaces (Component 6)
        fs_correlations = self.compare_forgestream_profiles(project_ids)
        for space, weights in fs_correlations.items():
            for weight_name, corr in weights.items():
                if corr > TRANSFER_CORRELATION_THRESHOLD:
                    transferable.append({
                        "mode": f"forgestream_{space}",
                        "weight": weight_name,
                        "correlation": round(corr, 4),
                        "source_projects": project_ids,
                        "source_system": "forgestream",
                    })

        return transferable

    def transfer_weights(
        self, source_id: str, target_id: str, mode: str, confidence: float = 0.3
    ) -> dict[str, float] | None:
        """Blend source weights into target for transferable categories.

        Only transfers weights with correlation > threshold.
        Returns the new target weights, or None if transfer was skipped.
        """
        transferable = {t["weight"] for t in self.detect_transferable() if t["mode"] == mode}
        if not transferable:
            return None

        source_weights = self.load_weights(source_id).get(mode, {})
        target_weights = self.load_weights(target_id).get(mode, {})
        if not source_weights or not target_weights:
            return None

        blended = dict(target_weights)
        for k in transferable:
            if k in source_weights and k in blended:
                blended[k] = (1 - confidence) * blended[k] + confidence * source_weights[k]

        result = normalize_weights(blended)

        logger.info(
            f"CrossProject: transferred {len(transferable)} weights "
            f"from {source_id} to {target_id} mode={mode} confidence={confidence}"
        )
        return result

    def auto_seed_new_project(self, new_project_id: str) -> dict[str, dict[str, float]]:
        """Seed a new project with averaged weights from all existing projects.

        Only seeds transferable categories. Returns {mode: new_weights}.
        """
        existing = self.list_projects()
        if not existing or new_project_id in existing:
            return {}

        all_weights = {pid: self.load_weights(pid) for pid in existing}
        seeded: dict[str, dict[str, float]] = {}

        for mode in config.MODES:
            mode_defaults = config.MODE_DEFAULTS.get(mode, {})
            if not mode_defaults:
                continue

            # Average across all projects
            averaged = dict(mode_defaults)
            counts: dict[str, int] = {}
            sums: dict[str, float] = {}

            for pid in existing:
                weights = all_weights.get(pid, {}).get(mode, {})
                for k, v in weights.items():
                    sums[k] = sums.get(k, 0.0) + v
                    counts[k] = counts.get(k, 0) + 1

            for k in averaged:
                if k in sums and counts.get(k, 0) > 0:
                    avg = sums[k] / counts[k]
                    # Blend at low confidence
                    averaged[k] = (1 - AUTO_SEED_CONFIDENCE) * averaged[k] + AUTO_SEED_CONFIDENCE * avg

            seeded[mode] = normalize_weights(averaged)

        logger.info(f"CrossProject: auto-seeded {new_project_id} from {len(existing)} projects")
        return seeded

    @staticmethod
    def _pearson(values: list[float]) -> float:
        """Compute Pearson correlation with the index (trend detection)."""
        n = len(values)
        if n < 3:
            return 0.0
        xs = list(range(n))
        mean_x = sum(xs) / n
        mean_y = sum(values) / n
        cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values))
        std_x = math.sqrt(sum((x - mean_x) ** 2 for x in xs))
        std_y = math.sqrt(sum((y - mean_y) ** 2 for y in values))
        if std_x * std_y == 0:
            return 0.0
        return abs(cov / (std_x * std_y))
