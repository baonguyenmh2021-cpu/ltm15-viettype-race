
"""
LTM15 - VietType Race.

UDP discovery client.
Author: Nguyen

Responsibilities:
- Broadcast a DISCOVER request.
- Receive and validate HERE responses.
- Match protocol, version and nonce.
- Deduplicate discovered TCP endpoints.
- Return server information to the caller.
"""

import math
import secrets
import socket
import time

from common.constants import (
    DISCOVERY_MAX_ATTEMPTS,
    DISCOVERY_TIMEOUT_SECONDS,
    MAX_UDP_DATAGRAM_BYTES,
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
)

from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Final

from common.commands import DiscoveryMessage

from common.constants import (
    DISCOVERY_TIMEOUT_SECONDS,
    MAX_UDP_DATAGRAM_BYTES,
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
)

from common.protocol import (
    ProtocolError,
    decode_discovery,
    encode_discovery,
)

from common.validators import (
    ValidationError,
    validate_discovery_payload,
)


DEFAULT_BROADCAST_ADDRESS: Final[str] = (
    "255.255.255.255"
)

UDP_RECEIVE_BUFFER_SIZE: Final[int] = 65_535


# ==================================================
# 1. DISCOVERED SERVER MODEL
# ==================================================

@dataclass(frozen=True, slots=True)
class DiscoveredServer:
    """Information about a discovered TCP server."""

    host: str
    tcp_port: int
    server_name: str

    @property
    def endpoint(self) -> tuple[str, int]:

        return (
            self.host,
            self.tcp_port,
        )


# ==================================================
# 2. UDP DISCOVERY CLIENT
# ==================================================

class UDPDiscoveryClient:
    """IPv4 UDP client for LAN server discovery."""

    def __init__(
        self,
        udp_port: int,
        broadcast_address: str = (
            DEFAULT_BROADCAST_ADDRESS
        ),
        timeout: float = (
            DISCOVERY_TIMEOUT_SECONDS
        ),
    ) -> None:

        if (
            type(udp_port) is not int
            or not 1 <= udp_port <= 65535
        ):

            raise ValueError(
                "Invalid UDP port."
            )

        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or timeout <= 0
        ):

            raise ValueError(
                "Invalid discovery timeout."
            )

        self.udp_port = udp_port

        self.broadcast_address = str(
            IPv4Address(broadcast_address)
        )

        self.timeout = float(timeout)

    # ==============================================
    # 3. BUILD DISCOVER DATAGRAM
    # ==============================================

    def build_request(
        self,
        nonce: str,
    ) -> bytes:
        """Build one validated DISCOVER request."""

        payload = {
            "protocol": PROTOCOL_NAME,
            "version": PROTOCOL_VERSION,
            "nonce": nonce,
        }

        validate_discovery_payload(
            DiscoveryMessage.DISCOVER,
            payload,
        )

        return encode_discovery(
            DiscoveryMessage.DISCOVER,
            payload,
        )

    # ==============================================
    # 4. VALIDATE HERE RESPONSE
    # ==============================================

    def parse_response(
        self,
        datagram: bytes,
        address: tuple[str, int],
        expected_nonce: str,
    ) -> DiscoveredServer | None:
        """Return server information or ignore HERE."""

        if (
            not datagram
            or len(datagram) > MAX_UDP_DATAGRAM_BYTES
        ):

            return None

        source_host, source_port = address

        if source_port != self.udp_port:

            return None

        try:

            host = str(
                IPv4Address(source_host)
            )

        except ValueError:

            return None

        try:

            message = decode_discovery(
                datagram
            )

            if (
                message.command
                != DiscoveryMessage.HERE
            ):

                return None

            validate_discovery_payload(
                message.command,
                message.payload,
            )

        except (
            ProtocolError,
            ValidationError,
        ):

            return None

        payload = message.payload

        if (
            payload["protocol"]
            != PROTOCOL_NAME
        ):

            return None

        if (
            payload["version"]
            != PROTOCOL_VERSION
        ):

            return None

        if (
            payload["nonce"]
            != expected_nonce
        ):

            return None

        server_name = payload["server_name"]
        tcp_port = payload["tcp_port"]

        if not isinstance(server_name, str):

            return None

        if type(tcp_port) is not int:

            return None

        return DiscoveredServer(
            host=host,
            tcp_port=tcp_port,
            server_name=server_name,
        )

    # ==============================================
    # 5. SINGLE DISCOVERY ATTEMPT
    # ==============================================

    def discover_once(
        self,
    ) -> tuple[DiscoveredServer, ...]:
        """
        Send one DISCOVER and collect HERE responses.

        Return an empty tuple when no valid server
        responds within the discovery timeout.

        Socket errors are propagated to the caller.
        """

        nonce = secrets.token_hex(16)

        request = self.build_request(
            nonce
        )

        discovered: dict[
            tuple[str, int],
            DiscoveredServer,
        ] = {}

        with socket.socket(
            socket.AF_INET,
            socket.SOCK_DGRAM,
        ) as client:

            client.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_BROADCAST,
                1,
            )

            # Let the operating system choose
            # an available local UDP port.

            client.bind(
                ("0.0.0.0", 0)
            )

            client.settimeout(
                self.timeout
            )

            client.sendto(
                request,
                (
                    self.broadcast_address,
                    self.udp_port,
                ),
            )

            deadline = (
                time.monotonic()
                + self.timeout
            )

            while True:

                remaining = (
                    deadline
                    - time.monotonic()
                )

                if remaining <= 0:

                    break

                client.settimeout(
                    remaining
                )

                try:

                    datagram, address = (
                        client.recvfrom(
                            UDP_RECEIVE_BUFFER_SIZE
                        )
                    )

                except socket.timeout:

                    break

                except ConnectionResetError:

                    # Windows may report an ICMP
                    # error from an unreachable
                    # UDP destination.

                    continue

                server = self.parse_response(
                    datagram,
                    address,
                    expected_nonce=nonce,
                )

                if server is None:

                    continue

                # One entry per TCP endpoint.
                # Keep the first valid response.

                discovered.setdefault(
                    server.endpoint,
                    server,
                )

        return tuple(
            discovered.values()
        )


    # ==============================================
    # 6. DISCOVERY WITH RETRY
    # ==============================================

    def discover(
        self,
    ) -> tuple[DiscoveredServer, ...]:
        """
        Discover servers with bounded retries.

        Stop immediately after an attempt returns
        at least one valid server.

        Return an empty tuple after all attempts
        fail to discover a server.

        Socket errors are propagated to the caller.
        """

        for _ in range(DISCOVERY_MAX_ATTEMPTS):

            servers = self.discover_once()

            if servers:

                return servers

        return ()


# ==================================================
# 7. MANUAL CONNECTION FALLBACK
# ==================================================

def parse_manual_endpoint(
    host: str,
    port: str,
) -> tuple[str, int]:
    """
    Validate an IPv4 address and TCP port.

    Supports:
    - Localhost.
    - LAN IPv4 addresses.
    - Tailscale IPv4 addresses.

    Does not establish a TCP connection.
    """

    if not isinstance(host, str):

        raise ValueError(
            "IP address must be a string."
        )

    try:

        address = IPv4Address(
            host.strip()
        )

    except ValueError:

        raise ValueError(
            "Invalid IPv4 address."
        ) from None

    if (
        address.is_unspecified
        or address.is_multicast
        or address == IPv4Address(
            "255.255.255.255"
        )
    ):

        raise ValueError(
            "Invalid destination address."
        )

    if not isinstance(port, str):

        raise ValueError(
            "TCP port must be a string."
        )

    port_text = port.strip()

    if (
        not port_text
        or len(port_text) > 5
        or not port_text.isascii()
        or not port_text.isdecimal()
    ):

        raise ValueError(
            "TCP port must contain decimal digits."
        )

    tcp_port = int(port_text)

    if not 1 <= tcp_port <= 65535:

        raise ValueError(
            "TCP port must be between "
            "1 and 65535."
        )

    return (
        str(address),
        tcp_port,
    )
