from __future__ import annotations

import os
import plistlib
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentmeter_host.ipc.server import default_ipc_path

LABEL = "com.prabhavalabs.agentmeter"


class ServiceError(RuntimeError):
    """The macOS background bridge could not be managed."""


def bootstrap_launch_agent(
    domain: str,
    launch_agent: Path,
    *,
    attempts: int = 3,
    retry_delay_seconds: float = 0.2,
) -> None:
    """Load a recently replaced LaunchAgent after launchd releases its old job."""
    if attempts < 1 or retry_delay_seconds < 0:
        raise ValueError("launch agent retry settings are invalid")
    command = ["launchctl", "bootstrap", domain, str(launch_agent)]
    for attempt in range(attempts):
        result = subprocess.run(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            return
        if attempt < attempts - 1:
            time.sleep(retry_delay_seconds)
    raise subprocess.CalledProcessError(result.returncode, command)


@dataclass(frozen=True)
class ServicePaths:
    application_dir: Path
    executable: Path
    launch_agent: Path
    config: Path
    stdout_log: Path
    stderr_log: Path
    ipc_socket: Path

    @classmethod
    def for_home(cls, home: Path) -> ServicePaths:
        application_dir = home / "Library/Application Support/AgentMeter"
        logs = application_dir / "logs"
        return cls(
            application_dir=application_dir,
            executable=application_dir / "venv/bin/agentmeter",
            launch_agent=home / "Library/LaunchAgents" / f"{LABEL}.plist",
            config=application_dir / "config.toml",
            stdout_log=logs / "bridge.log",
            stderr_log=logs / "bridge-error.log",
            ipc_socket=default_ipc_path(),
        )


def launch_agent_document(paths: ServicePaths) -> dict[str, Any]:
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(paths.executable),
            "run",
            "--config",
            str(paths.config),
            "--ipc-path",
            str(paths.ipc_socket),
        ],
        "WorkingDirectory": str(paths.application_dir),
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "PYTHONUNBUFFERED": "1",
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Background",
        "StandardOutPath": str(paths.stdout_log),
        "StandardErrorPath": str(paths.stderr_log),
    }


def install_service(source_root: Path, *, home: Path | None = None) -> ServicePaths:
    if sys.platform != "darwin":
        raise ServiceError("background installation is currently supported only on macOS")
    source_root = source_root.resolve()
    if (
        not (source_root / "pyproject.toml").is_file()
        or not (source_root / "config.example.toml").is_file()
    ):
        raise ServiceError("run service installation from the AgentMeter repository root")

    resolved_home = (home or Path.home()).resolve()
    paths = ServicePaths.for_home(resolved_home)
    legacy_config = resolved_home / ".config/AgentMeter/config.toml"
    paths.application_dir.mkdir(parents=True, exist_ok=True)
    paths.stdout_log.parent.mkdir(parents=True, exist_ok=True)
    paths.launch_agent.parent.mkdir(parents=True, exist_ok=True)
    paths.config.parent.mkdir(parents=True, exist_ok=True)
    if not paths.config.exists():
        config_source = (
            legacy_config if legacy_config.exists() else source_root / "config.example.toml"
        )
        shutil.copyfile(config_source, paths.config)

    try:
        rotate_service_logs(paths)
        subprocess.run(
            [sys.executable, "-m", "venv", str(paths.application_dir / "venv")],
            check=True,
        )
        subprocess.run(
            [
                str(paths.application_dir / "venv/bin/python"),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--upgrade",
                str(source_root),
            ],
            check=True,
        )
        temporary_plist = paths.launch_agent.with_suffix(".plist.tmp")
        with temporary_plist.open("wb") as plist_file:
            plistlib.dump(launch_agent_document(paths), plist_file, sort_keys=True)
        temporary_plist.replace(paths.launch_agent)

        domain = f"gui/{os.getuid()}"
        subprocess.run(
            ["launchctl", "bootout", f"{domain}/{LABEL}"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        bootstrap_launch_agent(domain, paths.launch_agent)
        subprocess.run(
            ["launchctl", "kickstart", f"{domain}/{LABEL}"],
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ServiceError("could not install the AgentMeter background bridge") from error
    return paths


def service_is_loaded(*, home: Path | None = None) -> bool:
    if sys.platform != "darwin":
        return False
    result = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def service_ipc_is_reachable(path: Path, *, timeout_seconds: float = 0.2) -> bool:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout_seconds)
    try:
        client.connect(str(path))
    except OSError:
        return False
    finally:
        client.close()
    return True


def rotate_service_logs(
    paths: ServicePaths,
    *,
    maximum_bytes: int = 1_000_000,
    backups: int = 3,
) -> None:
    if maximum_bytes < 1 or backups < 1:
        raise ValueError("log rotation bounds must be positive")
    for log in (paths.stdout_log, paths.stderr_log):
        try:
            if log.stat().st_size <= maximum_bytes:
                continue
        except FileNotFoundError:
            continue
        oldest = log.with_name(f"{log.name}.{backups}")
        oldest.unlink(missing_ok=True)
        for index in range(backups - 1, 0, -1):
            source = log.with_name(f"{log.name}.{index}")
            if source.exists():
                source.replace(log.with_name(f"{log.name}.{index + 1}"))
        log.replace(log.with_name(f"{log.name}.1"))


def uninstall_service(*, home: Path | None = None) -> ServicePaths:
    paths = ServicePaths.for_home((home or Path.home()).resolve())
    if sys.platform != "darwin":
        raise ServiceError("background installation is currently supported only on macOS")
    domain = f"gui/{os.getuid()}"
    subprocess.run(
        ["launchctl", "bootout", f"{domain}/{LABEL}"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        paths.launch_agent.unlink(missing_ok=True)
    except OSError as error:
        raise ServiceError("could not remove the AgentMeter launch agent") from error
    return paths
