import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
FIXTURE_PATH = ROOT / "fixtures/local-snapshot-v1.json"


def local_config(
    source_path: Path,
    *,
    provider_ids: tuple[str, ...] = ("disk", "memory"),
    poll_interval_seconds: int = 60,
):
    from agentmeter_host.config import HostConfig
    from agentmeter_host.normalization import DisplayPreferences

    return HostConfig(
        poll_interval_seconds=poll_interval_seconds,
        provider_ids=provider_ids,
        display=DisplayPreferences(
            brightness_percent=61,
            alert_thresholds=(70, 90),
            sound_enabled=True,
            dim_after_seconds=240,
            screen_off_after_seconds=900,
        ),
        source="local-json",
        source_path=source_path,
    )


def fixture_document() -> dict:
    return json.loads(FIXTURE_PATH.read_text())


def write_document(tmp_path: Path, document: object) -> Path:
    path = tmp_path / "local-snapshot.json"
    path.write_text(json.dumps(document))
    return path


def test_build_application_selects_local_snapshot_session(monkeypatch, tmp_path) -> None:
    import agentmeter_host.application as application
    from agentmeter_host.local_source import LocalSnapshotCollector

    observed_factories = []

    def fake_controller(*_args, **kwargs):
        observed_factories.append(kwargs["collector_session_factory"])
        return object()

    monkeypatch.setattr(application, "BridgeController", fake_controller)
    monkeypatch.setattr(application, "BleTransport", lambda _backend: object())
    monkeypatch.setattr(application, "IpcServer", lambda _path, *, api: object())

    application.build_application(
        local_config(FIXTURE_PATH),
        ipc_path=tmp_path / "bridge.sock",
        settings_path=tmp_path / "settings.json",
        history_path=tmp_path / "history.sqlite3",
        backend_factory=lambda **_kwargs: object(),
    )

    assert observed_factories == [LocalSnapshotCollector]


@pytest.mark.asyncio
async def test_collect_local_snapshot_projects_fixture_in_configured_order(monkeypatch) -> None:
    import agentmeter_host.local_source as local_source

    generated_at_epoch = fixture_document()["generatedAtEpoch"]
    monkeypatch.setattr(local_source, "_now_epoch", lambda: generated_at_epoch + 120)
    config = local_config(
        FIXTURE_PATH,
        provider_ids=("memory", "network", "disk"),
        poll_interval_seconds=120,
    )

    snapshot = await local_source.collect_local_snapshot(config, message_id=42)

    assert snapshot["schemaVersion"] == 1
    assert snapshot["messageId"] == 42
    assert snapshot["generatedAtEpoch"] == generated_at_epoch + 120
    assert snapshot["staleAfterSeconds"] == 360
    assert [provider["id"] for provider in snapshot["providers"]] == [
        "memory",
        "network",
        "disk",
    ]
    assert [provider["status"] for provider in snapshot["providers"]] == [
        "ok",
        "unavailable",
        "ok",
    ]
    assert snapshot["providers"][1] == {
        "id": "network",
        "name": "Network",
        "status": "unavailable",
        "windows": [],
    }
    assert snapshot["providers"][2]["windows"][0]["usedPercent"] == 62
    assert snapshot["display"] == {
        "brightnessPercent": 61,
        "dimAfterSeconds": 240,
        "screenOffAfterSeconds": 900,
        "alertThresholds": [70, 90],
        "soundEnabled": True,
    }
    assert snapshot["event"] is None


@pytest.mark.asyncio
async def test_collect_local_snapshot_reports_missing_file(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    with pytest.raises(LocalSourceError, match="file was not found"):
        await collect_local_snapshot(local_config(tmp_path / "missing.json"))


@pytest.mark.asyncio
async def test_collect_local_snapshot_rejects_invalid_json(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    path = tmp_path / "local-snapshot.json"
    path.write_text("{not-json")

    with pytest.raises(LocalSourceError, match="not valid JSON"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.asyncio
async def test_collect_local_snapshot_rejects_more_than_eight_providers(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    document = fixture_document()
    template = document["providers"][0]
    document["providers"] = [
        {**template, "id": f"disk_{index}", "name": f"Disk {index}"} for index in range(9)
    ]
    path = write_document(tmp_path, document)

    with pytest.raises(LocalSourceError, match="between 1 and 8"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.asyncio
async def test_collect_local_snapshot_rejects_bad_provider_id(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    document = fixture_document()
    document["providers"][0]["id"] = "Disk with spaces"
    path = write_document(tmp_path, document)

    with pytest.raises(LocalSourceError, match="provider id is invalid"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.asyncio
async def test_collect_local_snapshot_rejects_percent_above_100(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    document = fixture_document()
    document["providers"][0]["windows"][0]["usedPercent"] = 101
    path = write_document(tmp_path, document)

    with pytest.raises(LocalSourceError, match="usedPercent must be an integer"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.asyncio
async def test_collect_local_snapshot_rejects_string_percent(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    document = fixture_document()
    document["providers"][0]["windows"][0]["usedPercent"] = "62"
    path = write_document(tmp_path, document)

    with pytest.raises(LocalSourceError, match="usedPercent must be an integer"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.parametrize("key", ["usedPercent", "resetAtEpoch"])
@pytest.mark.asyncio
async def test_collect_local_snapshot_requires_nullable_window_fields(tmp_path, key) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    document = fixture_document()
    del document["providers"][0]["windows"][0][key]
    path = write_document(tmp_path, document)

    with pytest.raises(LocalSourceError, match=rf"{key} is required"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.asyncio
async def test_collect_local_snapshot_ignores_unknown_keys(monkeypatch, tmp_path) -> None:
    import agentmeter_host.local_source as local_source

    document = fixture_document()
    document["private"] = "top-secret"
    document["providers"][0]["account"] = "private-provider"
    document["providers"][0]["windows"][0]["detail"] = "private-window"
    path = write_document(tmp_path, document)
    monkeypatch.setattr(
        local_source,
        "_now_epoch",
        lambda: document["generatedAtEpoch"] + 60,
    )

    snapshot = await local_source.collect_local_snapshot(local_config(path))
    encoded = json.dumps(snapshot)

    assert "top-secret" not in encoded
    assert "private-provider" not in encoded
    assert "private-window" not in encoded


@pytest.mark.asyncio
async def test_collect_local_snapshot_downgrades_old_ok_providers(monkeypatch, tmp_path) -> None:
    import agentmeter_host.local_source as local_source

    document = fixture_document()
    document["providers"][1]["status"] = "error"
    path = write_document(tmp_path, document)
    monkeypatch.setattr(
        local_source,
        "_now_epoch",
        lambda: document["generatedAtEpoch"] + 181,
    )

    snapshot = await local_source.collect_local_snapshot(local_config(path))

    assert [provider["status"] for provider in snapshot["providers"]] == ["stale", "error"]


@pytest.mark.asyncio
async def test_collect_local_snapshot_rejects_oversize_file(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    path = tmp_path / "local-snapshot.json"
    path.write_bytes(b" " * 65_537)

    with pytest.raises(LocalSourceError, match="65536-byte limit"):
        await collect_local_snapshot(local_config(path))


@pytest.mark.asyncio
async def test_collect_local_snapshot_enforces_encoded_device_limit(tmp_path) -> None:
    from agentmeter_host.local_source import LocalSourceError, collect_local_snapshot

    label = "\N{GRINNING FACE}" * 23
    providers = []
    for provider_index in range(8):
        providers.append(
            {
                "id": f"provider_{provider_index}",
                "name": label,
                "status": "ok",
                "windows": [
                    {
                        "kind": f"window_{window_index}",
                        "label": label,
                        "usedPercent": 50,
                        "resetAtEpoch": None,
                    }
                    for window_index in range(3)
                ],
            }
        )
    path = write_document(
        tmp_path,
        {"schemaVersion": 1, "generatedAtEpoch": 1, "providers": providers},
    )
    config = local_config(path, provider_ids=tuple(provider["id"] for provider in providers))

    with pytest.raises(LocalSourceError, match="4096-byte device limit"):
        await collect_local_snapshot(config)
