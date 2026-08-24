import json
from pathlib import Path

import pytest
from agentmeter_host import __version__
from agentmeter_host.cli import main
from agentmeter_host.codexbar import CodexBarError
from helpers import device_snapshot

ROOT = Path(__file__).parents[2]


def write_local_config(tmp_path: Path, source_path: Path) -> Path:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        f"""
[general]
poll_interval_seconds = 60
providers = ["memory", "disk"]
source = "local-json"
source_path = {json.dumps(str(source_path))}

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )
    return config_path


def test_cli_prints_version(capsys) -> None:
    try:
        main(["--version"])
    except SystemExit as error:
        assert error.code == 0

    assert capsys.readouterr().out.strip() == f"AgentMeter {__version__}"


def test_cli_without_command_prints_help(capsys) -> None:
    assert main([]) == 0
    assert "Desktop bridge for the AgentMeter usage display." in capsys.readouterr().out


def test_snapshot_command_prints_device_json(monkeypatch, capsys) -> None:
    import agentmeter_host.cli as cli

    observed_providers = []

    async def fake_collect(config):
        observed_providers.extend(config.provider_ids)
        return device_snapshot()

    monkeypatch.setattr(cli, "select_collector", lambda _config: fake_collect)

    assert main(["snapshot", "--config", str(ROOT / "config.example.toml")]) == 0
    assert json.loads(capsys.readouterr().out) == device_snapshot()
    assert observed_providers == ["codex", "claude", "gemini", "cursor"]


def test_pretty_snapshot_command_prints_only_device_visible_windows(monkeypatch, capsys) -> None:
    import agentmeter_host.cli as cli

    snapshot = device_snapshot()
    first_window = snapshot["providers"][0]["windows"][0]
    snapshot["providers"][0]["windows"] = [
        {**first_window, "kind": f"window-{index}"} for index in range(5)
    ]

    async def fake_collect(_config):
        return snapshot

    monkeypatch.setattr(cli, "select_collector", lambda _config: fake_collect)

    assert main(["snapshot", "--pretty", "--config", str(ROOT / "config.example.toml")]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert [window["kind"] for window in printed["providers"][0]["windows"]] == [
        "window-0",
        "window-1",
        "window-2",
    ]


def test_doctor_requires_codexbar_for_snapshot_collection(monkeypatch, capsys) -> None:
    import agentmeter_host.cli as cli

    monkeypatch.setattr(cli, "default_config_path", lambda: ROOT / "config.example.toml")
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)

    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "[MISSING] CodexBar command" in output
    assert "[WARN] Could not read CodexBar provider list" in output
    assert "Install CodexBar before running `agentmeter snapshot`." in output


def test_doctor_reports_missing_configuration(monkeypatch, tmp_path, capsys) -> None:
    import agentmeter_host.cli as cli

    config_path = tmp_path / "missing.toml"
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/local/bin/codexbar")
    monkeypatch.setattr(
        cli,
        "read_enabled_provider_ids",
        lambda _command: pytest.fail("provider check should be skipped"),
    )

    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "[MISSING] Configuration file" in output
    assert "CodexBar provider" not in output
    assert f"Copy config.example.toml to {config_path}." in output


def test_doctor_reports_enabled_codexbar_providers(monkeypatch, capsys) -> None:
    import agentmeter_host.cli as cli

    observed_commands = []
    monkeypatch.setattr(cli, "default_config_path", lambda: ROOT / "config.example.toml")
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/local/bin/codexbar")
    monkeypatch.setattr(
        cli,
        "read_enabled_provider_ids",
        lambda command: (
            observed_commands.append(command) or frozenset({"codex", "claude", "gemini", "cursor"})
        ),
    )

    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "[OK] CodexBar providers enabled: codex, claude, gemini, cursor" in output
    assert observed_commands == ["/usr/local/bin/codexbar"]


def test_snapshot_command_reads_local_json_source(tmp_path, capsys) -> None:
    config_path = write_local_config(tmp_path, ROOT / "fixtures/local-snapshot-v1.json")

    assert main(["snapshot", "--config", str(config_path)]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert [provider["id"] for provider in snapshot["providers"]] == ["memory", "disk"]
    assert snapshot["providers"][0]["windows"][0]["usedPercent"] == 47
    assert snapshot["display"]["brightnessPercent"] == 55
    assert snapshot["staleAfterSeconds"] == 180


def test_snapshot_command_reports_invalid_local_json(tmp_path, capsys) -> None:
    source_path = tmp_path / "invalid.json"
    source_path.write_text("{not-json")
    config_path = write_local_config(tmp_path, source_path)

    assert main(["snapshot", "--config", str(config_path)]) == 1
    assert "AgentMeter: local snapshot file is not valid JSON" in capsys.readouterr().err


def test_doctor_accepts_valid_local_json_without_codexbar(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    import agentmeter_host.cli as cli

    source_path = ROOT / "fixtures/local-snapshot-v1.json"
    config_path = write_local_config(tmp_path, source_path)
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        cli,
        "read_enabled_provider_ids",
        lambda _command: pytest.fail("CodexBar provider check should be skipped"),
    )

    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "[MISSING] CodexBar command" in output
    assert f"[OK] Local snapshot file: {source_path} (2 providers," in output
    assert "Install CodexBar" not in output


def test_doctor_rejects_missing_local_json_file(monkeypatch, tmp_path, capsys) -> None:
    import agentmeter_host.cli as cli

    source_path = tmp_path / "missing.json"
    config_path = write_local_config(tmp_path, source_path)
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        cli,
        "read_enabled_provider_ids",
        lambda _command: pytest.fail("CodexBar provider check should be skipped"),
    )

    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert f"[MISSING] Local snapshot file: {source_path}" in output
    assert "file was not found" in output


def test_doctor_treats_codexbar_provider_check_as_informational_for_local_source(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    import agentmeter_host.cli as cli

    config_path = write_local_config(tmp_path, ROOT / "fixtures/local-snapshot-v1.json")
    observed_commands = []
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/local/bin/codexbar")
    monkeypatch.setattr(
        cli,
        "read_enabled_provider_ids",
        lambda command: observed_commands.append(command) or frozenset(),
    )

    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "[INFO] CodexBar provider disabled (not required): memory" in output
    assert "[INFO] CodexBar provider disabled (not required): disk" in output
    assert observed_commands == ["/usr/local/bin/codexbar"]


def test_doctor_rejects_local_snapshot_that_cannot_fit_device_message(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    import agentmeter_host.cli as cli
    from agentmeter_host.local_source import LocalSourceError

    source_path = ROOT / "fixtures/local-snapshot-v1.json"
    config_path = write_local_config(tmp_path, source_path)

    def fail_inspection(_config):
        raise LocalSourceError("snapshot exceeds the 4096-byte device limit")

    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    monkeypatch.setattr(cli, "inspect_local_snapshot", fail_inspection)

    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert f"[MISSING] Local snapshot file: {source_path}" in output
    assert "snapshot exceeds the 4096-byte device limit" in output


def test_doctor_reports_disabled_codexbar_provider(monkeypatch, capsys) -> None:
    import agentmeter_host.cli as cli

    monkeypatch.setattr(cli, "default_config_path", lambda: ROOT / "config.example.toml")
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/local/bin/codexbar")
    monkeypatch.setattr(
        cli,
        "read_enabled_provider_ids",
        lambda _command: frozenset({"codex", "gemini", "cursor"}),
    )

    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "[MISSING] CodexBar provider disabled: claude" in output
    assert "Run: codexbar config enable --provider claude" in output


@pytest.mark.parametrize(
    "reason",
    [
        "provider list command exited with code 2",
        "provider list command timed out",
        "provider list was not valid JSON",
    ],
    ids=["command-failure", "timeout", "malformed-json"],
)
def test_doctor_warns_when_provider_list_cannot_be_read(reason, monkeypatch, capsys) -> None:
    import agentmeter_host.cli as cli

    def fail(_command):
        raise CodexBarError(reason)

    monkeypatch.setattr(cli, "default_config_path", lambda: ROOT / "config.example.toml")
    monkeypatch.setattr(cli, "find_spec", lambda _name: object())
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/local/bin/codexbar")
    monkeypatch.setattr(cli, "read_enabled_provider_ids", fail)

    assert main(["doctor"]) == 0
    assert f"[WARN] Could not read CodexBar provider list ({reason})" in capsys.readouterr().out


def test_send_command_runs_one_live_bridge_tick(monkeypatch) -> None:
    import agentmeter_host.cli as cli

    calls = []
    selected_collector = object()

    async def fake_run_bridge(config, *, once, collector, on_error):
        calls.append((config.provider_ids, once, collector, on_error is not None))

    monkeypatch.setattr(cli, "run_bridge", fake_run_bridge, raising=False)
    monkeypatch.setattr(cli, "select_collector", lambda _config: selected_collector)

    assert main(["send", "--config", str(ROOT / "config.example.toml")]) == 0
    assert calls == [(("codex", "claude", "gemini", "cursor"), True, selected_collector, True)]


def test_run_command_starts_continuous_bridge(monkeypatch) -> None:
    import agentmeter_host.cli as cli

    calls = []

    async def fake_run_application(config, *, ipc_path, stop_event, parent_pid):
        calls.append((config.provider_ids, ipc_path, stop_event.is_set(), parent_pid))

    monkeypatch.setattr(cli, "run_desktop_application", fake_run_application, raising=False)

    ipc_path = Path("/tmp/agentmeter-test.sock")
    assert (
        main(
            [
                "run",
                "--config",
                str(ROOT / "config.example.toml"),
                "--ipc-path",
                str(ipc_path),
                "--parent-pid",
                "2468",
            ]
        )
        == 0
    )
    assert calls == [(("codex", "claude", "gemini", "cursor"), ipc_path, False, 2468)]


def test_run_command_reports_when_another_bridge_owns_the_socket(
    monkeypatch,
    capsys,
) -> None:
    import agentmeter_host.cli as cli

    async def fake_run_application(*_args, **_kwargs):
        raise OSError("AgentMeter bridge is already running")

    monkeypatch.setattr(cli, "run_desktop_application", fake_run_application, raising=False)

    assert main(["run", "--config", str(ROOT / "config.example.toml")]) == 1
    assert "AgentMeter bridge is already running" in capsys.readouterr().err


def test_ipc_path_command_prints_runtime_socket(monkeypatch, tmp_path, capsys) -> None:
    import agentmeter_host.cli as cli

    expected = tmp_path / "bridge.sock"
    monkeypatch.setattr(cli, "default_ipc_path", lambda: expected)

    assert main(["ipc-path"]) == 0
    assert capsys.readouterr().out.strip() == str(expected)


def test_service_install_uses_requested_source(monkeypatch, tmp_path, capsys) -> None:
    import agentmeter_host.cli as cli

    calls = []
    paths = type(
        "Paths",
        (),
        {
            "launch_agent": tmp_path / "agentmeter.plist",
            "config": tmp_path / "config.toml",
            "stderr_log": tmp_path / "error.log",
        },
    )()
    monkeypatch.setattr(
        cli,
        "install_service",
        lambda source: calls.append(source) or paths,
        raising=False,
    )

    assert main(["service", "install", "--source", str(tmp_path)]) == 0
    assert calls == [tmp_path]
    output = capsys.readouterr().out
    assert "Background bridge installed and started" in output
    assert str(paths.launch_agent) in output


def test_service_status_reports_loaded_launch_agent(monkeypatch, tmp_path, capsys) -> None:
    import agentmeter_host.cli as cli

    monkeypatch.setattr(cli, "service_is_loaded", lambda: True, raising=False)
    monkeypatch.setattr(
        cli,
        "ServicePaths",
        type(
            "ServicePaths",
            (),
            {
                "for_home": staticmethod(
                    lambda _home: type(
                        "Paths",
                        (),
                        {
                            "stderr_log": tmp_path / "bridge-error.log",
                            "ipc_socket": tmp_path / "bridge.sock",
                        },
                    )()
                )
            },
        ),
        raising=False,
    )
    monkeypatch.setattr(cli, "service_ipc_is_reachable", lambda _path: True)

    assert main(["service", "status"]) == 0
    output = capsys.readouterr().out
    assert "AgentMeter background bridge: running" in output
    assert "Desktop connection: ready" in output
