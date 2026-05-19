"""Sandbox Detection -- aligned with CC's sandbox.rs.

Detects runtime environment (container, VM, bare metal) using the
same checks as CC's SandboxDetectionInputs. Provides filesystem
isolation mode recommendations for Hive workers.

CC detection signals (sandbox.rs):
  1. /.dockerenv exists -> Docker container
  2. /run/.containerenv exists -> Podman container
  3. /proc/1/cgroup contains "docker" or "lxc" -> cgroup-detected container
  4. Platform: macOS uses seatbelt, Linux uses namespaces

Filesystem isolation modes (sandbox.rs):
  Off           -- No isolation (current Sentinel behavior)
  WorkspaceOnly -- Worker can only access its worktree directory
  AllowList     -- Worker can access worktree + specified extra paths
"""

from __future__ import annotations

import platform
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

import config


class ContainerRuntime(str, Enum):
    NONE = "none"
    DOCKER = "docker"
    PODMAN = "podman"
    LXC = "lxc"
    UNKNOWN_CONTAINER = "unknown_container"


class FilesystemIsolationMode(str, Enum):
    OFF = "off"
    WORKSPACE_ONLY = "workspace_only"
    ALLOW_LIST = "allow_list"


@dataclass
class SandboxStatus:
    """Runtime environment detection result."""
    platform: str = ""
    is_container: bool = False
    container_runtime: ContainerRuntime = ContainerRuntime.NONE
    has_namespace_support: bool = False
    has_seatbelt: bool = False
    recommended_isolation: FilesystemIsolationMode = FilesystemIsolationMode.OFF
    detection_signals: list[str] = field(default_factory=list)


def detect_sandbox_environment() -> SandboxStatus:
    """Detect the runtime environment using CC's canonical checks."""
    status = SandboxStatus(platform=platform.system().lower())

    # 1. Docker detection
    if Path("/.dockerenv").exists():
        status.is_container = True
        status.container_runtime = ContainerRuntime.DOCKER
        status.detection_signals.append("/.dockerenv exists")

    # 2. Podman detection
    if Path("/run/.containerenv").exists():
        status.is_container = True
        if status.container_runtime == ContainerRuntime.NONE:
            status.container_runtime = ContainerRuntime.PODMAN
        status.detection_signals.append("/run/.containerenv exists")

    # 3. Cgroup detection
    cgroup_path = Path("/proc/1/cgroup")
    if cgroup_path.exists():
        try:
            cgroup_content = cgroup_path.read_text()
            if "docker" in cgroup_content:
                status.is_container = True
                if status.container_runtime == ContainerRuntime.NONE:
                    status.container_runtime = ContainerRuntime.DOCKER
                status.detection_signals.append("/proc/1/cgroup contains 'docker'")
            elif "lxc" in cgroup_content:
                status.is_container = True
                if status.container_runtime == ContainerRuntime.NONE:
                    status.container_runtime = ContainerRuntime.LXC
                status.detection_signals.append("/proc/1/cgroup contains 'lxc'")
        except (PermissionError, OSError):
            pass

    # 4. Platform capabilities
    if status.platform == "linux":
        try:
            result = subprocess.run(
                ["unshare", "--help"], capture_output=True, timeout=5,
            )
            status.has_namespace_support = result.returncode == 0
            if status.has_namespace_support:
                status.detection_signals.append("unshare available")
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass

    elif status.platform == "darwin":
        status.has_seatbelt = Path("/usr/bin/sandbox-exec").exists()
        if status.has_seatbelt:
            status.detection_signals.append("sandbox-exec available")

    # 5. Recommend isolation mode
    if status.is_container:
        status.recommended_isolation = FilesystemIsolationMode.OFF
    elif status.has_namespace_support:
        status.recommended_isolation = FilesystemIsolationMode.WORKSPACE_ONLY
    elif status.has_seatbelt:
        status.recommended_isolation = FilesystemIsolationMode.ALLOW_LIST
    else:
        status.recommended_isolation = FilesystemIsolationMode.OFF

    return status


@dataclass
class WorkerIsolationConfig:
    """Filesystem isolation configuration for a Hive worker."""
    mode: FilesystemIsolationMode = FilesystemIsolationMode.OFF
    workspace_path: str = ""
    allowed_paths: list[str] = field(default_factory=list)

    SYSTEM_ALLOW_LIST: list[str] = field(default_factory=lambda: [
        "/usr/bin",
        "/usr/local/bin",
        "/tmp",
        str(config.STATE_DIR),
    ])


def build_worker_isolation(worktree_path: str,
                           sandbox_status: Optional[SandboxStatus] = None,
                           extra_paths: Optional[list[str]] = None) -> WorkerIsolationConfig:
    """Build isolation config for a Hive worker."""
    if sandbox_status is None:
        sandbox_status = detect_sandbox_environment()

    iso_config = WorkerIsolationConfig(
        mode=sandbox_status.recommended_isolation,
        workspace_path=worktree_path,
    )

    if iso_config.mode == FilesystemIsolationMode.ALLOW_LIST:
        iso_config.allowed_paths = list(iso_config.SYSTEM_ALLOW_LIST)
        if extra_paths:
            iso_config.allowed_paths.extend(extra_paths)

    return iso_config
