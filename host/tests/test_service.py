import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from agentmeter_host.service import (
    LABEL,
    ServicePaths,
    bootstrap_launch_agent,
    install_service,
    launch_agent_document,
    rotate_service_logs,
)


def test_service_paths_keep_runtime_and_logs_in_user_library(tmp_path: Path) -> None:
    paths = ServicePaths.for_home(tmp_path)

    assert paths.application_dir == tmp_path / "Library/Application Support/AgentMeter"
    assert paths.executable == paths.application_dir / "venv/bin/agentmeter"
    assert paths.launch_agent == tmp_path / "Library/LaunchAgents" / f"{LABEL}.plist"
    assert paths.config == tmp_path / "Library/Application Support/AgentMeter/config.toml"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS configuration path")
def test_service_config_matches_cli_default_on_macos() -> None:
    from agentmeter_host.cli import default_config_path

    assert ServicePaths.for_home(Path.home()).config == default_config_path()


def test_launch_agent_runs_bridge_at_login_with_homebrew_on_path(tmp_path: Path) -> None:
    paths = ServicePaths.for_home(tmp_path)
    expected_config = tmp_path / "Library/Application Support/AgentMeter/config.toml"

    document = launch_agent_document(paths)

    assert document["Label"] == LABEL
    assert document["ProgramArguments"] == [
        str(paths.executable),
        "run",
        "--config",
        str(expected_config),
        "--ipc-path",
        str(paths.ipc_socket),
    ]
    assert document["RunAtLoad"] is True
    assert document["KeepAlive"] is True
    assert document["EnvironmentVariables"]["PATH"].startswith("/opt/homebrew/bin:")
    assert document["StandardOutPath"] == str(paths.stdout_log)
    assert document["StandardErrorPath"] == str(paths.stderr_log)


@pytest.fixture
def service_install_environment(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    source_root = tmp_path / "source"
    source_root.mkdir()
    (source_root / "pyproject.toml").write_text("[project]\nname = 'agentmeter-host'\n")
    (source_root / "config.example.toml").write_text("example configuration\n")
    home = tmp_path / "home"

    monkeypatch.setattr("agentmeter_host.service.sys.platform", "darwin")
    monkeypatch.setattr(
        "agentmeter_host.service.subprocess.run",
        lambda command, **_kwargs: CompletedProcess(command, 0),
    )
    return source_root, home


def test_install_service_copies_example_when_no_config_exists(
    service_install_environment: tuple[Path, Path],
) -> None:
    source_root, home = service_install_environment

    paths = install_service(source_root, home=home)

    assert paths.config.read_text() == "example configuration\n"


def test_install_service_copies_legacy_config_without_removing_it(
    service_install_environment: tuple[Path, Path],
) -> None:
    source_root, home = service_install_environment
    legacy_config = home / ".config/AgentMeter/config.toml"
    legacy_config.parent.mkdir(parents=True)
    legacy_config.write_text("legacy configuration\n")

    paths = install_service(source_root, home=home)

    assert paths.config.read_text() == "legacy configuration\n"
    assert legacy_config.read_text() == "legacy configuration\n"


def test_install_service_does_not_overwrite_existing_config(
    service_install_environment: tuple[Path, Path],
) -> None:
    source_root, home = service_install_environment
    paths = ServicePaths.for_home(home)
    paths.config.parent.mkdir(parents=True)
    paths.config.write_text("current configuration\n")
    legacy_config = home / ".config/AgentMeter/config.toml"
    legacy_config.parent.mkdir(parents=True)
    legacy_config.write_text("legacy configuration\n")

    installed_paths = install_service(source_root, home=home)

    assert installed_paths.config.read_text() == "current configuration\n"
    assert legacy_config.read_text() == "legacy configuration\n"


def test_log_rotation_is_fixed_and_bounded(tmp_path: Path) -> None:
    paths = ServicePaths.for_home(tmp_path)
    paths.stdout_log.parent.mkdir(parents=True)
    paths.stdout_log.write_text("x" * 20)
    paths.stdout_log.with_name("bridge.log.1").write_text("older")

    rotate_service_logs(paths, maximum_bytes=10, backups=2)

    assert paths.stdout_log.with_name("bridge.log.1").read_text() == "x" * 20
    assert paths.stdout_log.with_name("bridge.log.2").read_text() == "older"
    assert not paths.stdout_log.exists()


def test_bootstrap_retries_while_launchd_releases_the_previous_job(
    tmp_path: Path, monkeypatch
) -> None:
    attempts = iter([5, 0])
    pauses: list[float] = []

    def run(command, **kwargs):
        return CompletedProcess(command, next(attempts))

    monkeypatch.setattr("agentmeter_host.service.subprocess.run", run)
    monkeypatch.setattr("agentmeter_host.service.time.sleep", pauses.append)

    bootstrap_launch_agent("gui/501", tmp_path / "agentmeter.plist")

    assert pauses == [0.2]
