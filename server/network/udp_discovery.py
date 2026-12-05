
"""
LTM15 - VietType Race.

UDP discovery server.
Author: Nguyen

Responsibilities:
- Receive UDP DISCOVER datagrams.
- Validate protocol and payload.
- Reply with HERE through unicast.
- Ignore invalid or unsupported requests.
"""

import logging
import socket
import threading
import random

from ipaddress import IPv4Address
from typing import Final

from common.commands import DiscoveryMessage

from common.constants import (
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


LOGGER = logging.getLogger(__name__)

UDP_RECEIVE_TIMEOUT: Final[float] = 0.2

# Receive a complete IPv4 UDP datagram before
# applying the smaller application-level limit.
UDP_RECEIVE_BUFFER_SIZE: Final[int] = 65_535


class UDPDiscoveryServer:
    """IPv4 UDP server for LAN discovery."""

    # ==============================================
    # 1. INITIALIZATION
    # ==============================================

    def __init__(
        self,
        host: str,
        udp_port: int,
        tcp_port: int,
        server_name: str = "VietType Race",
        loss: float = 0.0,
    ) -> None:

        self.host = str(IPv4Address(host))

        if (
            type(udp_port) is not int
            or not 0 <= udp_port <= 65535
        ):
            raise ValueError(
                "Invalid UDP port."
            )

        if (
            type(tcp_port) is not int
            or not 1 <= tcp_port <= 65535
        ):
            raise ValueError(
                "Invalid TCP port."
            )

        self.udp_port = udp_port
        self.tcp_port = tcp_port
        self.server_name = server_name

        if (
            type(loss) not in (int, float)
            or not 0.0 <= loss <= 1.0
        ):
            raise ValueError(
                "Loss must be between 0 and 1."
            )
        self.loss = float(loss)
        
        # Validate the response configuration early.
        payload = self._create_here_payload(
            "validation"
        )

        validate_discovery_payload(
            DiscoveryMessage.HERE,
            payload,
        )

        encode_discovery(
            DiscoveryMessage.HERE,
            payload,
        )

        self.ready = threading.Event()

        self.bound_address: (
            tuple[str, int] | None
        ) = None

        self._stop_event = threading.Event()

        self._start_lock = threading.Lock()
        self._started = False

    # ==============================================
    # 2. SERVER STATE
    # ==============================================

    @property
    def is_stopping(self) -> bool:

        return self._stop_event.is_set()

    def stop(self) -> None:
        """Request discovery server shutdown."""

        self._stop_event.set()

    # ==============================================
    # 3. RESPONSE PAYLOAD
    # ==============================================

    def _create_here_payload(
        self,
        nonce: str,
    ) -> dict[str, object]:

        return {
            "protocol": PROTOCOL_NAME,
            "version": PROTOCOL_VERSION,
            "nonce": nonce,
            "server_name": self.server_name,
            "tcp_port": self.tcp_port,
        }

    # ==============================================
    # 4. PROCESS ONE UDP DATAGRAM
    # ==============================================

    def build_response(
        self,
        datagram: bytes,
    ) -> bytes | None:
        """Return HERE or ignore an invalid request."""

        if (
            not datagram
            or len(datagram) > MAX_UDP_DATAGRAM_BYTES
        ):
            return None

        try:

            message = decode_discovery(
                datagram
            )

            if (
                message.command
                != DiscoveryMessage.DISCOVER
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

        # Schema validation alone does not guarantee
        # protocol name and version compatibility.

        if (
            message.payload["protocol"]
            != PROTOCOL_NAME
        ):
            return None

        if (
            message.payload["version"]
            != PROTOCOL_VERSION
        ):
            return None

        nonce = message.payload["nonce"]

        if not isinstance(nonce, str):
            return None

        response_payload = (
            self._create_here_payload(nonce)
        )

        validate_discovery_payload(
            DiscoveryMessage.HERE,
            response_payload,
        )

        return encode_discovery(
            DiscoveryMessage.HERE,
            response_payload,
        )

    # ==============================================
    # 5. UDP LISTENER
    # ==============================================

    def serve_forever(self) -> None:
        """Receive DISCOVER requests until stopped."""

        with self._start_lock:

            if self._started:

                raise RuntimeError(
                    "UDPDiscoveryServer "
                    "cannot be restarted."
                )

            self._started = True

        try:

            if self.is_stopping:
                return

            with socket.socket(
                socket.AF_INET,
                socket.SOCK_DGRAM,
            ) as listener:

                listener.bind(
                    (
                        self.host,
                        self.udp_port,
                    )
                )

                listener.settimeout(
                    UDP_RECEIVE_TIMEOUT
                )

                self.bound_address = (
                    listener.getsockname()
                )

                LOGGER.info(
                    "UDP discovery listening on %s:%d",
                    *self.bound_address,
                )

                self.ready.set()

                while not self.is_stopping:

                    try:

                        datagram, address = (
                            listener.recvfrom(
                                UDP_RECEIVE_BUFFER_SIZE
                            )
                        )

                    except socket.timeout:
                        continue

                    except ConnectionResetError:

                        # Windows may report ICMP
                        # errors from earlier sends.

                        continue

                    if self.is_stopping:
                        break

                    response = self.build_response(
                        datagram
                    )

                    if response is None:
                        continue
                    if (
                        self.loss > 0.0
                        and random.random() < self.loss
                    ):

                        LOGGER.debug(
                            "Simulated HERE packet loss"
                        )

                        continue

                    try:

                        listener.sendto(
                            response,
                            address,
                        )

                    except OSError:

                        LOGGER.debug(
                            "UDP reply failed: %s",
                            address,
                        )

                        continue

                    LOGGER.debug(
                        "HERE sent to %s:%d",
                        *address,
                    )

        finally:

            self.stop()

            LOGGER.info(
                "UDP discovery stopped"
            )
