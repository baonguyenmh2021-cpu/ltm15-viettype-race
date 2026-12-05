
"""
LTM15 - VietType Race.

TCP network client foundation.
Author: Nguyen

Responsibilities:
- Validate the TCP endpoint.
- Establish an IPv4 TCP connection.
- Manage socket ownership.
- Protect transport state with a lock.
- Close connections safely.

Application handshake and network workers
will be integrated in subsequent modules.
"""

import math
import socket
import threading

from enum import StrEnum

from common.constants import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_SEND_TIMEOUT_SECONDS,
)

from client.network.udp_discovery import (
    parse_manual_endpoint,
)


# ==================================================
# 1. TCP TRANSPORT STATE
# ==================================================

class TransportState(StrEnum):
    """Local TCP transport lifecycle."""

    NEW = "NEW"
    CONNECTING = "CONNECTING"
    OPEN = "OPEN"
    CLOSED = "CLOSED"


# ==================================================
# 2. TCP NETWORK CLIENT
# ==================================================

class NetworkClient:
    """
    Manage one TCP connection lifecycle.

    A closed client cannot be restarted.
    Create a new instance for reconnection.

    The socket is owned by this object.
    Future network workers may borrow it,
    but must not close it directly.
    """

    def __init__(
        self,
        host: str,
        port: int,
        connect_timeout: float = (
            DEFAULT_CONNECT_TIMEOUT_SECONDS
        ),
        io_timeout: float = (
            DEFAULT_SEND_TIMEOUT_SECONDS
        ),
    ) -> None:

        # Validate the TCP endpoint.

        if type(port) is not int:

            raise ValueError(
                "TCP port must be an integer."
            )

        self._endpoint = parse_manual_endpoint(
            host,
            str(port),
        )

        # Validate timeout configuration.

        self.connect_timeout = (
            self._validate_timeout(
                connect_timeout
            )
        )

        self.io_timeout = (
            self._validate_timeout(
                io_timeout
            )
        )

        # Transport resources.

        self._socket: socket.socket | None = None

        self._state = TransportState.NEW

        self._lock = threading.Lock()

    # ==============================================
    # 3. CONFIGURATION VALIDATION
    # ==============================================

    @staticmethod
    def _validate_timeout(
        value: float,
    ) -> float:

        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value <= 0
        ):

            raise ValueError(
                "Timeout must be a finite "
                "positive number."
            )

        return float(value)

    # ==============================================
    # 4. PUBLIC PROPERTIES
    # ==============================================

    @property
    def endpoint(self) -> tuple[str, int]:

        return self._endpoint

    @property
    def state(self) -> TransportState:

        with self._lock:

            return self._state

    @property
    def is_connected(self) -> bool:

        return self.state is TransportState.OPEN

    @property
    def is_closed(self) -> bool:

        return self.state is TransportState.CLOSED

    # ==============================================
    # 5. ESTABLISH TCP CONNECTION
    # ==============================================

    def connect(self) -> None:
        """
        Establish a TCP connection.

        This is a blocking operation and must
        not run on the future GUI main thread.

        A failed or cancelled connection attempt
        leaves this instance in CLOSED state.
        """

        with self._lock:

            if self._state is not TransportState.NEW:

                raise RuntimeError(
                    "NetworkClient cannot connect "
                    "from state "
                    f"{self._state.value}."
                )

            self._state = (
                TransportState.CONNECTING
            )

        # Do not hold the state lock during
        # blocking socket operations.

        sock = None

        try:

            sock = socket.socket(
                socket.AF_INET,
                socket.SOCK_STREAM,
            )

            sock.settimeout(
                self.connect_timeout
            )

            sock.connect(
                self._endpoint
            )

            # Configure the shared socket timeout
            # before publishing it to workers.

            sock.settimeout(
                self.io_timeout
            )

            with self._lock:

                if (
                    self._state
                    is not TransportState.CONNECTING
                ):

                    raise ConnectionAbortedError(
                        "Connection attempt cancelled."
                    )

                self._socket = sock

                self._state = (
                    TransportState.OPEN
                )

                # Transfer ownership to self.

                sock = None

        finally:

            # Dispose of any socket whose ownership
            # was not successfully transferred.

            if sock is not None:

                self._dispose_socket(sock)

            with self._lock:

                if (
                    self._state
                    is TransportState.CONNECTING
                ):

                    self._state = (
                        TransportState.CLOSED
                    )

    # ==============================================
    # 6. BORROW CONNECTED SOCKET
    # ==============================================

    def get_socket(self) -> socket.socket:
        """
        Return the currently connected socket.

        Intended for future network workers.

        The caller does not own this socket.
        A concurrent close may invalidate it.
        """

        with self._lock:

            if (
                self._state
                is not TransportState.OPEN
                or self._socket is None
            ):

                raise RuntimeError(
                    "TCP socket is not connected."
                )

            return self._socket

    # ==============================================
    # 7. SOCKET RESOURCE CLEANUP
    # ==============================================

    @staticmethod
    def _dispose_socket(
        sock: socket.socket,
    ) -> None:

        try:

            sock.shutdown(
                socket.SHUT_RDWR
            )

        except OSError:

            pass

        finally:

            try:

                sock.close()

            except OSError:

                pass

    # ==============================================
    # 8. CLOSE CONNECTION
    # ==============================================

    def close(self) -> bool:
        """
        Close this transport.

        Return True for the first close request.
        Return False when already closed.

        If connect() is still running, its result
        will be discarded when it finishes.
        """

        with self._lock:

            if self._state is TransportState.CLOSED:

                return False

            self._state = (
                TransportState.CLOSED
            )

            sock = self._socket

            self._socket = None

        # Release the state lock before performing
        # socket shutdown and close.

        if sock is not None:

            self._dispose_socket(sock)

        return True
