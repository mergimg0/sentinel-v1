"""Tests for Sandbox Detection."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from sandbox_detection import (
    ContainerRuntime, FilesystemIsolationMode, SandboxStatus,
    detect_sandbox_environment, build_worker_isolation, WorkerIsolationConfig,
)


def test_detect_returns_sandbox_status():
    status = detect_sandbox_environment()
    assert isinstance(status, SandboxStatus)
    assert status.platform in ("darwin", "linux", "windows", "")


def test_platform_detected():
    status = detect_sandbox_environment()
    assert len(status.platform) > 0


def test_container_runtime_enum():
    assert ContainerRuntime.DOCKER.value == "docker"
    assert ContainerRuntime.PODMAN.value == "podman"
    assert ContainerRuntime.NONE.value == "none"


def test_isolation_mode_enum():
    assert FilesystemIsolationMode.OFF.value == "off"
    assert FilesystemIsolationMode.WORKSPACE_ONLY.value == "workspace_only"
    assert FilesystemIsolationMode.ALLOW_LIST.value == "allow_list"


def test_build_worker_isolation_off():
    status = SandboxStatus(
        platform="darwin",
        is_container=True,  # In container, isolation OFF
        recommended_isolation=FilesystemIsolationMode.OFF,
    )
    config = build_worker_isolation("/tmp/worktree", sandbox_status=status)
    assert config.mode == FilesystemIsolationMode.OFF
    assert config.workspace_path == "/tmp/worktree"


def test_build_worker_isolation_allowlist():
    status = SandboxStatus(
        platform="darwin",
        has_seatbelt=True,
        recommended_isolation=FilesystemIsolationMode.ALLOW_LIST,
    )
    config = build_worker_isolation("/tmp/worktree", sandbox_status=status)
    assert config.mode == FilesystemIsolationMode.ALLOW_LIST
    assert len(config.allowed_paths) > 0
    assert "/usr/bin" in config.allowed_paths


def test_build_worker_isolation_extra_paths():
    status = SandboxStatus(
        platform="darwin",
        has_seatbelt=True,
        recommended_isolation=FilesystemIsolationMode.ALLOW_LIST,
    )
    config = build_worker_isolation(
        "/tmp/worktree",
        sandbox_status=status,
        extra_paths=["/opt/tools"],
    )
    assert "/opt/tools" in config.allowed_paths


def test_macos_detection():
    """On macOS, should detect seatbelt availability."""
    status = detect_sandbox_environment()
    if status.platform == "darwin":
        # sandbox-exec should exist on macOS
        assert status.has_seatbelt or not Path("/usr/bin/sandbox-exec").exists()


def test_not_container_on_macos():
    """macOS is not a container (unless running in Docker Desktop)."""
    status = detect_sandbox_environment()
    if status.platform == "darwin":
        # Typically not a container on dev machine
        if not Path("/.dockerenv").exists():
            assert not status.is_container
