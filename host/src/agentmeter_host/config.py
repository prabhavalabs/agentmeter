from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_data_path

from agentmeter_host.normalization import DisplayPreferences

_DEVICE_IDENTIFIER = re.compile(r"[a-z0-9_-]{1,23}")


class ConfigError(ValueError):
    """AgentMeter configuration is missing or invalid."""


def application_support_path() -> Path:
    return user_data_path("AgentMeter", "Prabhava Labs")


def default_control_settings_path() -> Path:
    return application_support_path() / "control-state-v1.json"


def default_history_path() -> Path:
    return application_support_path() / "history.sqlite3"


def is_device_identifier(value: object) -> bool:
    return isinstance(value, str) and _DEVICE_IDENTIFIER.fullmatch(value) is not None


def _source_path(value: object) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError("general source_path must be a string")
    try:
        path = Path(value).expanduser()
    except RuntimeError as error:
        raise ConfigError("general source_path could not be expanded") from error
    if not path.is_absolute():
        raise ConfigError("general source_path must be absolute after '~' expansion")
    return path


@dataclass(frozen=True)
class TransportConfig:
    preferred: str = "ble"
    device_name_prefix: str = "AgentMeter"
    serial_port: str | None = None

    def __post_init__(self) -> None:
        if self.preferred not in {"ble", "serial"}:
            raise ConfigError("transport preferred must be 'ble' or 'serial'")
        if not self.device_name_prefix or len(self.device_name_prefix) > 24:
            raise ConfigError("transport device_name must contain between 1 and 24 characters")
        if self.preferred == "serial" and not self.serial_port:
            raise ConfigError("transport serial_port is required when preferred is 'serial'")


@dataclass(frozen=True)
class HostConfig:
    poll_interval_seconds: int
    provider_ids: tuple[str, ...]
    display: DisplayPreferences
    transport: TransportConfig = field(default_factory=TransportConfig)
    source: str = "codexbar"
    source_path: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.poll_interval_seconds, int) or self.poll_interval_seconds < 30:
            raise ConfigError("poll_interval_seconds must be at least 30")
        if not 1 <= len(self.provider_ids) <= 8 or len(set(self.provider_ids)) != len(
            self.provider_ids
        ):
            raise ConfigError("providers must contain between 1 and 8 unique IDs")
        if any(not is_device_identifier(provider_id) for provider_id in self.provider_ids):
            raise ConfigError(
                "provider IDs must use 1-23 lowercase letters, numbers, underscores, or hyphens"
            )
        if not isinstance(self.source, str) or self.source not in {"codexbar", "local-json"}:
            raise ConfigError("general source must be 'codexbar' or 'local-json'")
        if self.source == "local-json" and self.source_path is None:
            raise ConfigError("general source_path is required when source is 'local-json'")
        if self.source_path is not None and (
            not isinstance(self.source_path, Path) or not self.source_path.is_absolute()
        ):
            raise ConfigError("general source_path must be absolute after '~' expansion")


def load_config(path: Path) -> HostConfig:
    try:
        with path.open("rb") as config_file:
            document = tomllib.load(config_file)

        general = document["general"]
        display = document["display"]
        transport = document.get("transport", {})
        return HostConfig(
            poll_interval_seconds=general["poll_interval_seconds"],
            provider_ids=tuple(general["providers"]),
            display=DisplayPreferences(
                brightness_percent=display["brightness_percent"],
                alert_thresholds=tuple(display["alert_thresholds"]),
                sound_enabled=display["sound_enabled"],
                dim_after_seconds=display.get("dim_after_seconds", 300),
                screen_off_after_seconds=display.get("screen_off_after_seconds", 1_800),
            ),
            transport=TransportConfig(
                preferred=transport.get("preferred", "ble"),
                device_name_prefix=transport.get("device_name", "AgentMeter"),
                serial_port=transport.get("serial_port"),
            ),
            source=general.get("source", "codexbar"),
            source_path=_source_path(general.get("source_path")),
        )
    except ConfigError:
        raise
    except (OSError, KeyError, TypeError, ValueError) as error:
        message = f"could not load configuration {path}: missing or invalid settings"
        raise ConfigError(message) from error
