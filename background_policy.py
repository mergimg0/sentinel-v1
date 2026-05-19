"""Local background ownership policy configuration."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config
from node_identity import infer_node_id


@dataclass(frozen=True)
class CoordinatorConfig:
    type: str = "postgres"
    service: str = "cc-postgres-intel.tail1a330d.ts.net"
    database: str = "continuous_claude"
    user: str = "cc_app"
    password_file: str = "~/.claude/secrets/postgres-cc_app-password"
    docker_container: str = "continuous-claude-postgres"


@dataclass(frozen=True)
class BackgroundPolicy:
    node_id: str
    harness: str
    coordinator: CoordinatorConfig = field(default_factory=CoordinatorConfig)
    fail_closed_units: tuple[str, ...] = ()
    enabled: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)

    def unit_fail_closed(self, unit_id: str) -> bool:
        return unit_id in self.fail_closed_units


def default_policy_path() -> Path:
    return Path(
        os.environ.get("SENTINEL_BACKGROUND_POLICY")
        or str(config.SENTINEL_HOME / "background_policy.local.json")
    )


def _expand(value: str) -> str:
    return os.path.expandvars(os.path.expanduser(value))


def load_background_policy(path: Path | None = None) -> BackgroundPolicy:
    policy_path = path or default_policy_path()
    if not policy_path.exists():
        return BackgroundPolicy(
            node_id=os.environ.get("SENTINEL_NODE_ID", infer_node_id()),
            harness=config.HARNESS,
            fail_closed_units=(
                "autoresearch.scheduler",
                "meta_autoresearch.scheduler",
                "forgestream.bridge",
                "history.global_ingester",
                "autonomous_batch.executor",
                "meta_grpo.reducer",
                "meta_weight.promoter",
            ),
            metadata={"source": "defaults"},
        )

    data = json.loads(policy_path.read_text())
    coordinator_data = data.get("coordinator", {})
    coordinator = CoordinatorConfig(
        type=coordinator_data.get("type", "postgres"),
        service=coordinator_data.get("service", "cc-postgres-intel.tail1a330d.ts.net"),
        database=coordinator_data.get("database", "continuous_claude"),
        user=coordinator_data.get("user", "cc_app"),
        password_file=_expand(
            coordinator_data.get(
                "password_file",
                "~/.claude/secrets/postgres-cc_app-password",
            )
        ),
        docker_container=coordinator_data.get("docker_container", "continuous-claude-postgres"),
    )
    return BackgroundPolicy(
        node_id=data.get("node_id") or os.environ.get("SENTINEL_NODE_ID", infer_node_id()),
        harness=os.environ.get("SENTINEL_BACKGROUND_HARNESS") or config.HARNESS,
        coordinator=coordinator,
        fail_closed_units=tuple(data.get("fail_closed_units", [])),
        enabled=bool(data.get("enabled", True)),
        metadata=data.get("metadata", {}),
    )
