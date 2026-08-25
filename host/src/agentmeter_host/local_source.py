from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from agentmeter_host.config import HostConfig, is_device_identifier
from agentmeter_host.protocol import DeviceProtocolError, encode_device_snapshot

_MAX_SOURCE_BYTES = 65_536
_PROVIDER_STATUSES = {"ok", "stale", "error", "unavailable"}


class LocalSourceError(RuntimeError):
    """A local JSON snapshot cannot be represented by the device contract."""


def _is_integer(value: object, *, minimum: int = 0, maximum: int | None = None) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, int)
        and value >= minimum
        and (maximum is None or value <= maximum)
    )


def _is_label(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 23


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _now_epoch() -> int:
    return int(time.time())


def _validate_window(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise LocalSourceError("local snapshot window is invalid")
    kind = value.get("kind")
    if not is_device_identifier(kind):
        raise LocalSourceError("local snapshot window kind is invalid")
    label = value.get("label")
    if not _is_label(label):
        raise LocalSourceError("local snapshot window label must contain 1-23 characters")
    if "usedPercent" not in value:
        raise LocalSourceError("local snapshot window usedPercent is required")
    used_percent = value["usedPercent"]
    if used_percent is not None and not _is_integer(used_percent, maximum=100):
        raise LocalSourceError(
            "local snapshot usedPercent must be an integer from 0 to 100 or null"
        )
    if "resetAtEpoch" not in value:
        raise LocalSourceError("local snapshot window resetAtEpoch is required")
    reset_at_epoch = value["resetAtEpoch"]
    if reset_at_epoch is not None and not _is_integer(reset_at_epoch):
        raise LocalSourceError("local snapshot resetAtEpoch must be a non-negative integer or null")
    return {
        "kind": kind,
        "label": label,
        "usedPercent": used_percent,
        "resetAtEpoch": reset_at_epoch,
    }


def _validate_provider(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise LocalSourceError("local snapshot provider is invalid")
    provider_id = value.get("id")
    if not is_device_identifier(provider_id):
        raise LocalSourceError("local snapshot provider id is invalid")
    name = value.get("name")
    if not _is_label(name):
        raise LocalSourceError("local snapshot provider name must contain 1-23 characters")
    status = value.get("status")
    if not isinstance(status, str) or status not in _PROVIDER_STATUSES:
        raise LocalSourceError("local snapshot provider status is invalid")
    windows = value.get("windows")
    if not isinstance(windows, list) or len(windows) > 3:
        raise LocalSourceError("local snapshot provider windows must contain at most 3 items")
    return {
        "id": provider_id,
        "name": name,
        "status": status,
        "windows": [_validate_window(window) for window in windows],
    }


def load_local_snapshot(config: HostConfig) -> dict[str, Any]:
    """Read and strictly validate one bounded local source document."""
    path = config.source_path
    if path is None:
        raise LocalSourceError("local snapshot source_path is not configured")
    try:
        with path.open("rb") as source_file:
            payload = source_file.read(_MAX_SOURCE_BYTES + 1)
    except FileNotFoundError as error:
        raise LocalSourceError(f"local snapshot file was not found: {path}") from error
    except OSError as error:
        raise LocalSourceError(f"local snapshot file could not be read: {path}") from error
    if len(payload) > _MAX_SOURCE_BYTES:
        raise LocalSourceError("local snapshot file exceeds the 65536-byte limit")
    try:
        document = json.loads(payload, parse_constant=_reject_json_constant)
    except (RecursionError, UnicodeDecodeError, ValueError) as error:
        raise LocalSourceError("local snapshot file is not valid JSON") from error
    if not isinstance(document, dict):
        raise LocalSourceError("local snapshot document must be an object")
    schema_version = document.get("schemaVersion")
    if not _is_integer(schema_version) or schema_version != 1:
        raise LocalSourceError("local snapshot schemaVersion must be 1")
    generated_at_epoch = document.get("generatedAtEpoch")
    if not _is_integer(generated_at_epoch):
        raise LocalSourceError("local snapshot generatedAtEpoch must be a non-negative integer")
    providers = document.get("providers")
    if not isinstance(providers, list) or not 1 <= len(providers) <= 8:
        raise LocalSourceError("local snapshot providers must contain between 1 and 8 items")
    return {
        "schemaVersion": 1,
        "generatedAtEpoch": generated_at_epoch,
        "providers": [_validate_provider(provider) for provider in providers],
    }


def _project_local_snapshot(
    config: HostConfig,
    document: dict[str, Any],
    *,
    message_id: int = 0,
) -> dict[str, Any]:
    if not _is_integer(message_id, maximum=65_535):
        raise LocalSourceError("message_id must be an integer from 0 to 65535")
    now_epoch = _now_epoch()
    if now_epoch < 0:
        raise LocalSourceError("current time predates the device epoch")
    stale_after_seconds = max(180, min(3_600, config.poll_interval_seconds * 3))
    source_is_stale = now_epoch - document["generatedAtEpoch"] > stale_after_seconds
    providers_by_id = {provider["id"]: provider for provider in document["providers"]}
    providers = []
    for provider_id in config.provider_ids:
        provider = providers_by_id.get(provider_id)
        if provider is None:
            providers.append(
                {
                    "id": provider_id,
                    "name": provider_id.title(),
                    "status": "unavailable",
                    "windows": [],
                }
            )
            continue
        status = "stale" if source_is_stale and provider["status"] == "ok" else provider["status"]
        providers.append({**provider, "status": status})

    snapshot = {
        "schemaVersion": 1,
        "messageId": message_id,
        "generatedAtEpoch": now_epoch,
        "staleAfterSeconds": stale_after_seconds,
        "providers": providers,
        "display": {
            "brightnessPercent": config.display.brightness_percent,
            "dimAfterSeconds": config.display.dim_after_seconds,
            "screenOffAfterSeconds": config.display.screen_off_after_seconds,
            "alertThresholds": list(config.display.alert_thresholds),
            "soundEnabled": config.display.sound_enabled,
        },
        "event": None,
    }
    try:
        encode_device_snapshot(snapshot)
    except DeviceProtocolError as error:
        raise LocalSourceError(str(error)) from error
    return snapshot


def inspect_local_snapshot(config: HostConfig) -> dict[str, Any]:
    """Validate a local source file and its configured device projection."""
    document = load_local_snapshot(config)
    _project_local_snapshot(config, document)
    return document


async def collect_local_snapshot(
    config: HostConfig,
    *,
    message_id: int = 0,
) -> dict[str, Any]:
    document = await asyncio.to_thread(load_local_snapshot, config)
    return _project_local_snapshot(config, document, message_id=message_id)


class LocalSnapshotCollector:
    """Own one active local JSON snapshot collection session."""

    def __init__(self, config: HostConfig) -> None:
        self._config = config
        self._running = False

    async def __aenter__(self) -> LocalSnapshotCollector:
        self._running = True
        return self

    async def __aexit__(self, *_args: object) -> None:
        self._running = False

    async def collect(self, _config: HostConfig, *, message_id: int = 0) -> dict[str, Any]:
        if not self._running:
            raise RuntimeError("local snapshot collector is not running")
        return await collect_local_snapshot(self._config, message_id=message_id)
