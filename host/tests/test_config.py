from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


def test_load_config_reads_host_data_source_settings() -> None:
    from agentmeter_host.config import load_config

    config = load_config(ROOT / "config.example.toml")

    assert config.poll_interval_seconds == 300
    assert config.provider_ids == ("codex", "claude", "gemini", "cursor")
    assert config.display.brightness_percent == 55
    assert config.display.dim_after_seconds == 300
    assert config.display.screen_off_after_seconds == 1800
    assert config.display.alert_thresholds == (75, 90)
    assert config.display.sound_enabled is False
    assert config.transport.preferred == "ble"
    assert config.transport.device_name_prefix == "AgentMeter"
    assert config.transport.serial_port is None
    assert config.source == "codexbar"
    assert config.source_path is None


def test_load_config_rejects_unknown_snapshot_source(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 60
providers = ["disk"]
source = "remote-json"

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    with pytest.raises(ConfigError, match="source must be 'codexbar' or 'local-json'"):
        load_config(config_path)


def test_load_config_requires_path_for_local_json_source(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 60
providers = ["disk"]
source = "local-json"

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    with pytest.raises(ConfigError, match="source_path is required"):
        load_config(config_path)


def test_load_config_expands_local_json_home_path(monkeypatch, tmp_path) -> None:
    from agentmeter_host.config import load_config

    monkeypatch.setenv("HOME", str(tmp_path))
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 60
providers = ["disk"]
source = "local-json"
source_path = "~/snapshots/local.json"

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    config = load_config(config_path)

    assert config.source_path == tmp_path / "snapshots/local.json"


def test_load_config_rejects_relative_local_json_path(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 60
providers = ["disk"]
source = "local-json"
source_path = "snapshots/local.json"

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    with pytest.raises(ConfigError, match="must be absolute"):
        load_config(config_path)


def test_host_config_accepts_up_to_eight_provider_ids() -> None:
    from agentmeter_host.config import HostConfig
    from agentmeter_host.normalization import DisplayPreferences

    provider_ids = tuple(f"provider-{index}" for index in range(8))

    config = HostConfig(
        poll_interval_seconds=60,
        provider_ids=provider_ids,
        display=DisplayPreferences(55, (75, 90), False),
    )

    assert config.provider_ids == provider_ids


def test_load_config_reports_invalid_provider_list(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 60
providers = ["codex", "codex"]

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    with pytest.raises(ConfigError, match="providers must contain between 1 and 8 unique IDs"):
        load_config(config_path)


def test_load_config_rejects_provider_id_that_device_cannot_represent(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 60
providers = ["Codex with spaces"]

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    with pytest.raises(ConfigError, match="lowercase letters, numbers, underscores, or hyphens"):
        load_config(config_path)


def test_load_config_rejects_too_frequent_polling(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
poll_interval_seconds = 10
providers = ["codex"]

[display]
brightness_percent = 55
alert_thresholds = [75, 90]
sound_enabled = false
"""
    )

    with pytest.raises(ConfigError, match="poll_interval_seconds must be at least 30"):
        load_config(config_path)


def test_load_config_reports_missing_file(tmp_path) -> None:
    from agentmeter_host.config import ConfigError, load_config

    config_path = tmp_path / "missing.toml"

    with pytest.raises(ConfigError, match=f"could not load configuration {config_path}"):
        load_config(config_path)


def test_control_plane_paths_share_application_support(monkeypatch, tmp_path) -> None:
    import agentmeter_host.config as config

    monkeypatch.setattr(config, "user_data_path", lambda *_args: tmp_path / "AgentMeter")

    assert config.default_control_settings_path() == tmp_path / "AgentMeter/control-state-v1.json"
    assert config.default_history_path() == tmp_path / "AgentMeter/history.sqlite3"
