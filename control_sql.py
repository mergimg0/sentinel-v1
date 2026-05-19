"""Coordinator SQL client for Sentinel control-plane writes."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from background_policy import BackgroundPolicy, load_background_policy

DOCKER_CANDIDATES = (
    "/usr/local/bin/docker",
    "/opt/homebrew/bin/docker",
    "/Applications/Docker.app/Contents/Resources/bin/docker",
)


def resolve_docker(command: str = "docker") -> str:
    """Resolve Docker across Intel Homebrew, Apple Silicon Homebrew, and app installs."""
    if "/" in command:
        return command
    found = shutil.which(command)
    if found:
        return found
    for candidate in DOCKER_CANDIDATES:
        path = Path(candidate)
        if path.exists() and path.is_file():
            return str(path)
    return command


class ControlSqlClient:
    """Run SQL against the active Postgres coordinator via local Docker psql."""

    def __init__(
        self,
        policy: BackgroundPolicy | None = None,
        *,
        docker: str = "docker",
        timeout: int = 8,
    ) -> None:
        self.policy = policy or load_background_policy()
        self.docker = resolve_docker(docker)
        self.timeout = timeout

    def _password(self) -> str:
        path = Path(os.path.expandvars(os.path.expanduser(self.policy.coordinator.password_file)))
        with path.open("r", encoding="utf-8") as handle:
            return handle.read().strip()

    def psql(
        self,
        sql: str,
        *,
        at: bool = True,
        field_separator: str | None = None,
    ) -> str:
        """Execute SQL through the local Postgres container's psql client.

        The local container provides the psql binary; `-h` points at the active
        coordinator service identity from the local background policy.
        """
        if not self.policy.enabled:
            raise RuntimeError("control-plane policy disabled")
        if self.policy.coordinator.type != "postgres":
            raise RuntimeError(f"unsupported coordinator backend: {self.policy.coordinator.type}")

        cfg = self.policy.coordinator
        args = [
            self.docker,
            "exec",
            "-i",
            "-e",
            "PGPASSWORD",
            cfg.docker_container,
            "psql",
            "-h",
            cfg.service,
            "-U",
            cfg.user,
            "-d",
            cfg.database,
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
        ]
        if at:
            args.append("-At")
        if field_separator is not None:
            args.extend(["-F", field_separator])

        env = os.environ.copy()
        env["PGPASSWORD"] = self._password()
        proc = subprocess.run(
            args,
            input=sql,
            text=True,
            capture_output=True,
            timeout=self.timeout,
            check=True,
            env=env,
        )
        return proc.stdout
