from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import signal
import sys
import time
from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path

from platformdirs import user_config_path

from agentmeter_host import __version__
from agentmeter_host.application import run_desktop_application
from agentmeter_host.codexbar import CodexBarError, read_enabled_provider_ids
from agentmeter_host.config import ConfigError, load_config
from agentmeter_host.ipc.fake import SCENARIOS, run_fake_server
from agentmeter_host.ipc.server import default_ipc_path
from agentmeter_host.local_source import LocalSourceError, inspect_local_snapshot
from agentmeter_host.normalization import NormalizationError
from agentmeter_host.protocol import (
    DeviceProtocolError,
    encode_device_snapshot,
    project_device_snapshot,
)
from agentmeter_host.runtime import run_bridge
from agentmeter_host.service import (
    ServiceError,
    ServicePaths,
    install_service,
    service_ipc_is_reachable,
    service_is_loaded,
    uninstall_service,
)
from agentmeter_host.snapshot import select_collector
from agentmeter_host.transport.ble import TransportError


def default_config_path() -> Path:
    return user_config_path("AgentMeter", "Prabhava Labs") / "config.toml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentmeter",
        description="Desktop bridge for the AgentMeter usage display.",
    )
    parser.add_argument("--version", action="version", version=f"AgentMeter {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("doctor", help="Check the local development environment")
    snapshot_parser = subparsers.add_parser(
        "snapshot", help="Collect and print one device-ready snapshot"
    )
    snapshot_parser.add_argument(
        "--config",
        type=Path,
        default=default_config_path(),
        help="Path to the AgentMeter TOML configuration",
    )
    snapshot_parser.add_argument("--pretty", action="store_true", help="Indent the JSON output")
    for command, help_text in (
        ("send", "Collect and send one live snapshot to the display"),
        ("run", "Run the AgentMeter communication bridge continuously"),
    ):
        bridge_parser = subparsers.add_parser(command, help=help_text)
        bridge_parser.add_argument(
            "--config",
            type=Path,
            default=default_config_path(),
            help="Path to the AgentMeter TOML configuration",
        )
        if command == "run":
            bridge_parser.add_argument(
                "--ipc-path",
                type=Path,
                default=default_ipc_path(),
                help="Private Unix socket used by the desktop application",
            )
            bridge_parser.add_argument(
                "--parent-pid",
                type=int,
                help="Stop the bridge when this owning desktop process exits",
            )
    subparsers.add_parser("ipc-path", help="Print the desktop bridge socket path")
    fake_parser = subparsers.add_parser(
        "fake-server",
        help="Run a deterministic bridge for desktop interface development",
    )
    fake_parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    fake_parser.add_argument(
        "--ipc-path",
        type=Path,
        default=default_ipc_path(),
        help="Private Unix socket used by the desktop application",
    )
    service_parser = subparsers.add_parser(
        "service", help="Install or manage the macOS background bridge"
    )
    service_actions = service_parser.add_subparsers(dest="service_action", required=True)
    install_parser = service_actions.add_parser(
        "install", help="Install and start the bridge at login"
    )
    install_parser.add_argument(
        "--source",
        type=Path,
        default=Path.cwd(),
        help="AgentMeter repository root",
    )
    service_actions.add_parser("status", help="Show whether the bridge is running")
    service_actions.add_parser("uninstall", help="Stop and remove the launch agent")
    return parser


def run_doctor() -> int:
    config_path = default_config_path()
    try:
        config = load_config(config_path)
    except ConfigError:
        config = None
    config_ready = config is not None
    codexbar_command = shutil.which("codexbar")
    checks = [
        ("Python 3.11 or later", sys.version_info >= (3, 11)),
        ("Bluetooth library", find_spec("bleak") is not None),
        ("HTTP library", find_spec("httpx") is not None),
        ("CodexBar command", codexbar_command is not None),
        ("Configuration file", config_ready),
    ]

    print(f"AgentMeter {__version__}")
    print(f"Configuration: {config_path}")
    for label, available in checks:
        marker = "OK" if available else "MISSING"
        print(f"[{marker}] {label}")

    codexbar_required = config is None or config.source == "codexbar"
    required_ready = all(
        available for label, available in checks if codexbar_required or label != "CodexBar command"
    )
    if config is not None and config.source == "local-json":
        try:
            document = inspect_local_snapshot(config)
        except LocalSourceError as error:
            required_ready = False
            print(f"[MISSING] Local snapshot file: {config.source_path} ({error})")
        else:
            age_seconds = max(0, int(time.time()) - document["generatedAtEpoch"])
            print(
                f"[OK] Local snapshot file: {config.source_path} "
                f"({len(document['providers'])} providers, {age_seconds}s old)"
            )
    if config is not None:
        if codexbar_command is None:
            print("[WARN] Could not read CodexBar provider list (CodexBar command was not found)")
        else:
            try:
                enabled_provider_ids = read_enabled_provider_ids(codexbar_command)
            except CodexBarError as error:
                print(f"[WARN] Could not read CodexBar provider list ({error})")
            else:
                disabled_provider_ids = tuple(
                    provider_id
                    for provider_id in config.provider_ids
                    if provider_id not in enabled_provider_ids
                )
                if disabled_provider_ids:
                    if codexbar_required:
                        required_ready = False
                        for provider_id in disabled_provider_ids:
                            print(f"[MISSING] CodexBar provider disabled: {provider_id}")
                            print(f"Run: codexbar config enable --provider {provider_id}")
                    else:
                        for provider_id in disabled_provider_ids:
                            print(
                                f"[INFO] CodexBar provider disabled (not required): {provider_id}"
                            )
                else:
                    providers = ", ".join(config.provider_ids)
                    print(f"[OK] CodexBar providers enabled: {providers}")
    if codexbar_required and codexbar_command is None:
        print("Install CodexBar before running `agentmeter snapshot`.")
    if not config_ready:
        if config_path.is_file():
            print(f"Fix invalid settings in {config_path}.")
        else:
            print(f"Copy config.example.toml to {config_path}.")
    return 0 if required_ready else 1


def run_snapshot(config_path: Path, *, pretty: bool) -> int:
    try:
        config = load_config(config_path)
        snapshot = asyncio.run(select_collector(config)(config))
        payload = encode_device_snapshot(snapshot)
    except (
        ConfigError,
        CodexBarError,
        LocalSourceError,
        NormalizationError,
        DeviceProtocolError,
    ) as error:
        print(f"AgentMeter: {error}", file=sys.stderr)
        return 1

    if pretty:
        print(json.dumps(project_device_snapshot(snapshot), ensure_ascii=False, indent=2))
    else:
        print(payload.decode("utf-8"))
    return 0


def run_bridge_command(
    config_path: Path,
    *,
    once: bool,
    ipc_path: Path | None = None,
    parent_pid: int | None = None,
) -> int:
    try:
        config = load_config(config_path)

        def report(error: Exception) -> None:
            print(f"AgentMeter: {error}", file=sys.stderr)

        if once:
            asyncio.run(
                run_bridge(
                    config,
                    once=True,
                    collector=select_collector(config),
                    on_error=report,
                )
            )
        else:

            async def run_application() -> None:
                stop_event = asyncio.Event()
                loop = asyncio.get_running_loop()
                for active_signal in (signal.SIGINT, signal.SIGTERM):
                    loop.add_signal_handler(active_signal, stop_event.set)
                await run_desktop_application(
                    config,
                    ipc_path=ipc_path,
                    stop_event=stop_event,
                    parent_pid=parent_pid,
                )

            asyncio.run(run_application())
    except (
        ConfigError,
        CodexBarError,
        LocalSourceError,
        NormalizationError,
        OSError,
        DeviceProtocolError,
        TransportError,
    ) as error:
        print(f"AgentMeter: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


def run_fake_server_command(scenario: str, ipc_path: Path) -> int:
    try:

        async def execute() -> None:
            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()
            for active_signal in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(active_signal, stop_event.set)
            await run_fake_server(scenario, ipc_path, stop_event)

        asyncio.run(execute())
    except (OSError, ValueError) as error:
        print(f"AgentMeter: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


def run_service_command(action: str, *, source: Path | None = None) -> int:
    try:
        if action == "install":
            paths = install_service(source or Path.cwd())
            print("Background bridge installed and started.")
            print(f"Launch agent: {paths.launch_agent}")
            print(f"Configuration: {paths.config}")
            print(f"Error log: {paths.stderr_log}")
            return 0
        if action == "uninstall":
            paths = uninstall_service()
            print("Background bridge stopped and launch agent removed.")
            print(f"Configuration and logs were kept in {paths.application_dir}.")
            return 0
        paths = ServicePaths.for_home(Path.home())
        loaded = service_is_loaded()
        reachable = service_ipc_is_reachable(paths.ipc_socket)
        print(f"AgentMeter background bridge: {'running' if loaded else 'stopped'}")
        print(f"Desktop connection: {'ready' if reachable else 'unavailable'}")
        print(f"IPC socket: {paths.ipc_socket}")
        print(f"Error log: {paths.stderr_log}")
        return 0 if loaded and reachable else 1
    except ServiceError as error:
        print(f"AgentMeter: {error}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return run_doctor()
    if args.command == "snapshot":
        return run_snapshot(args.config, pretty=args.pretty)
    if args.command == "send":
        return run_bridge_command(args.config, once=True)
    if args.command == "run":
        return run_bridge_command(
            args.config,
            once=False,
            ipc_path=args.ipc_path,
            parent_pid=args.parent_pid,
        )
    if args.command == "ipc-path":
        print(default_ipc_path())
        return 0
    if args.command == "fake-server":
        return run_fake_server_command(args.scenario, args.ipc_path)
    if args.command == "service":
        return run_service_command(
            args.service_action,
            source=getattr(args, "source", None),
        )

    parser.print_help()
    return 0
