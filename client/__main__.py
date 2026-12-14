"""Launch the VietType Race desktop client or run a headless network selftest."""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address
import logging
import os
import time

from client.features.auth.controller import AuthController
from client.features.lobby.controller import LobbyController
from client.network.client_session import ClientSession
from client.network.request_tracker import RequestResult
from common.commands import ClientCommand
from common.constants import DEFAULT_CLIENT_HOST, UDP_PORT_BASE


DEFAULT_TCP_PORT = 9012
DEFAULT_UDP_PORT = UDP_PORT_BASE + 12


@dataclass(frozen=True, slots=True)
class ClientConfig:
    """Validated command-line options for the VietType Race client."""

    host: str
    port: int
    udp_port: int
    selftest: bool = False


def _ipv4_host(value: str) -> str:
    try:
        return str(IPv4Address(value.strip()))
    except ValueError:
        raise argparse.ArgumentTypeError("Host must be a valid IPv4 address.") from None


def _valid_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Port must be an integer.") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port must be between 1 and 65535.")
    return port


def parse_client_args(argv: Sequence[str] | None = None) -> ClientConfig:
    """Parse command-line options for GUI startup or headless network selftest."""
    parser = argparse.ArgumentParser(description="LTM15 - VietType Race Desktop Client")
    parser.add_argument(
        "--host",
        type=_ipv4_host,
        default=DEFAULT_CLIENT_HOST,
        help="Server IPv4 address (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=_valid_port,
        default=DEFAULT_TCP_PORT,
        help=f"Server TCP port (default: {DEFAULT_TCP_PORT}).",
    )
    parser.add_argument(
        "--udp-port",
        type=_valid_port,
        default=DEFAULT_UDP_PORT,
        help=f"UDP discovery port (default: {DEFAULT_UDP_PORT}).",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="Run a headless network check (connect, GUEST, LIST_ROOMS) without opening Tkinter.",
    )
    args = parser.parse_args(argv)
    return ClientConfig(
        host=args.host,
        port=args.port,
        udp_port=args.udp_port,
        selftest=args.selftest,
    )


def run_selftest(host: str, port: int, *, timeout: float = 5.0) -> int:
    """Verify TCP HELLO, GUEST session entry, and LIST_ROOMS without a display."""
    guest_name = f"SelfTest{os.getpid() % 10000}_{int(time.monotonic() * 1000) % 10000}"
    session = ClientSession(host, port, connect_timeout=timeout, io_timeout=timeout)
    try:
        hello = session.connect()
        identity = AuthController(session).enter_guest(guest_name)
        rooms = LobbyController(session).list_rooms(page=1)
        server_name = hello.response.payload["data"].get("server_name", f"{host}:{port}")
        print(
            f"Đạt: selftest {host}:{port} thành công "
            f"(server={server_name}, guest={identity.display_name}, rooms={rooms.total})."
        )
        return 0
    except Exception as exc:
        print(f"SAI: selftest {host}:{port} thất bại ({exc}).")
        return 1
    finally:
        try:
            if session.is_ready:
                request = session.send_request(ClientCommand.QUIT, {}, timeout=1.0)
                while time.monotonic() < request.deadline:
                    updates = session.poll()
                    if updates.disconnected or any(
                        isinstance(item, RequestResult) and item.request == request
                        for item in updates.items
                    ):
                        break
                    time.sleep(0.02)
        except Exception:
            pass
        session.close()


def _run_gui(config: ClientConfig) -> int:
    import tkinter as tk

    from client.features.connection.controller import ConnectionController
    from client.features.connection.view import ConnectionView
    from client.network.udp_discovery import UDPDiscoveryClient

    root = tk.Tk()
    controller = ConnectionController(UDPDiscoveryClient(config.udp_port))
    ConnectionView(
        root,
        controller,
        default_host=config.host,
        default_port=config.port,
    )
    root.mainloop()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_client_args(argv)
    logging.basicConfig(level=logging.INFO)
    if config.selftest:
        return run_selftest(config.host, config.port)
    return _run_gui(config)


if __name__ == "__main__":
    raise SystemExit(main())
