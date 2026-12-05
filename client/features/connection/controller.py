"""Network actions for the Connection screen."""

import time
from dataclasses import dataclass

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult
from client.network.udp_discovery import DiscoveredServer, UDPDiscoveryClient, parse_manual_endpoint
from common.commands import ClientCommand


@dataclass(frozen=True, slots=True)
class ConnectionInfo:
    host: str
    port: int
    server_name: str
    protocol_version: str


class ConnectionController:
    """Keep one negotiated session. Run network actions serially off the UI thread."""

    def __init__(self, discovery: UDPDiscoveryClient) -> None:
        self._discovery = discovery
        self.session: ClientSession | None = None

    @property
    def udp_port(self) -> int:
        return self._discovery.udp_port

    @property
    def is_connected(self) -> bool:
        return self.session is not None and self.session.is_ready

    def discover(self) -> tuple[DiscoveredServer, ...]:
        return self._discovery.discover()

    def connect(self, host: str, port: str) -> ConnectionInfo:
        if self.session is not None:
            raise RuntimeError("Disconnect the current session first.")
        address, tcp_port = parse_manual_endpoint(host, port)
        session = ClientSession(address, tcp_port)
        # ClientSession closes its resources if the HELLO handshake fails.
        response = session.connect().response
        data = response.payload["data"]
        server_name = data.get("server_name")
        if not isinstance(server_name, str) or not server_name.strip():
            server_name = f"{address}:{tcp_port}"
        self.session = session
        return ConnectionInfo(address, tcp_port, server_name, data["version"])

    def disconnect(self) -> None:
        session = self.session
        if session is None:
            return
        self.session = None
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
        except (ConnectionError, RequestSubmissionError):
            # The transport can close while QUIT is being queued.
            pass
        finally:
            session.close()
