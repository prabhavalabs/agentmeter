from __future__ import annotations

import signal

import httpx
import pytest
from helpers import dashboard_snapshot, provider_usage


class _FakeProcess:
    def __init__(self, *, pid: int = 4321) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0

    def terminate(self) -> None:
        self.terminate_calls += 1

    def kill(self) -> None:
        self.kill_calls += 1

    async def wait(self) -> int:
        self.returncode = 0
        return 0


@pytest.mark.asyncio
async def test_loopback_clients_ignore_proxy_environment(monkeypatch) -> None:
    from agentmeter_host.codexbar import CodexBarClient

    observed_kwargs: list[dict[str, object]] = []
    real_async_client = httpx.AsyncClient

    def async_client(**kwargs):
        observed_kwargs.append(kwargs)
        return real_async_client(**kwargs)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/dashboard/v1/snapshot":
            return httpx.Response(200, json=dashboard_snapshot())
        if request.url.path == "/usage":
            provider_id = request.url.params["provider"]
            return httpx.Response(200, json=[provider_usage(provider_id)])
        assert request.url.path == "/health"
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setattr("agentmeter_host.codexbar.httpx.AsyncClient", async_client)
    client = CodexBarClient(
        port=46_213,
        token="test-secret",
        transport=httpx.MockTransport(handle),
    )

    assert await client.fetch_snapshot() == dashboard_snapshot()
    assert await client.fetch_provider_usages(("codex",)) == {"codex": provider_usage("codex")}
    assert await client.is_healthy()
    assert len(observed_kwargs) == 3
    assert all(kwargs.get("trust_env") is False for kwargs in observed_kwargs)


def test_claude_shim_prefers_runtime_sibling_then_falls_back_to_path(tmp_path, monkeypatch) -> None:
    from agentmeter_host.codexbar import _installed_claude_shim

    runtime_directory = tmp_path / "runtime"
    path_directory = tmp_path / "path"
    runtime_directory.mkdir()
    path_directory.mkdir()
    sibling = runtime_directory / "agentmeter-claude-probe"
    path_command = path_directory / "agentmeter-claude-probe"
    for command in (sibling, path_command):
        command.write_text("probe")
        command.chmod(0o755)

    monkeypatch.setattr(
        "agentmeter_host.codexbar.sys.executable", str(runtime_directory / "python")
    )
    monkeypatch.setenv("PATH", str(path_directory))

    assert _installed_claude_shim() == str(sibling)
    sibling.unlink()
    assert _installed_claude_shim() == str(path_command)
    path_command.unlink()
    assert _installed_claude_shim() is None


@pytest.mark.asyncio
async def test_server_starts_codexbar_in_a_new_session(monkeypatch) -> None:
    from agentmeter_host.codexbar import CodexBarClient, CodexBarServer

    process = _FakeProcess()
    observed_kwargs: dict[str, object] = {}

    async def create_subprocess_exec(*_arguments, **kwargs):
        observed_kwargs.update(kwargs)
        return process

    async def is_healthy(_client: CodexBarClient) -> bool:
        return True

    monkeypatch.setattr("agentmeter_host.codexbar._available_loopback_port", lambda: 46_213)
    monkeypatch.setattr(
        "agentmeter_host.codexbar.asyncio.create_subprocess_exec",
        create_subprocess_exec,
    )
    monkeypatch.setattr(CodexBarClient, "is_healthy", is_healthy)
    server = CodexBarServer(
        command="/fake/codexbar",
        claude_command="/fake/claude",
        claude_shim_command="/fake/agentmeter-claude-probe",
    )

    await server.__aenter__()
    process.returncode = 0
    await server.__aexit__(None, None, None)

    assert observed_kwargs["start_new_session"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("killpg_fails", [False, True])
async def test_server_stops_codexbar_process_group(monkeypatch, killpg_fails: bool) -> None:
    from agentmeter_host.codexbar import CodexBarServer

    process = _FakeProcess()
    observed_signals: list[tuple[int, int]] = []

    def killpg(process_id: int, requested_signal: int) -> None:
        observed_signals.append((process_id, requested_signal))
        if killpg_fails:
            raise ProcessLookupError

    monkeypatch.setattr("agentmeter_host.codexbar.os.killpg", killpg)
    server = CodexBarServer(command="/fake/codexbar")
    server._process = process

    await server._stop()

    assert observed_signals == [(process.pid, signal.SIGTERM)]
    assert process.terminate_calls == int(killpg_fails)
    assert process.kill_calls == 0
