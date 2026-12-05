
"""
LTM15 - VietType Race.

Thread-safe TCP connection registry.
Author: Nguyen

Responsibilities:
- Connection admission.
- Concurrent client limit.
- Connection lookup and removal.
- Server shutdown admission control.
"""

import threading

from enum import StrEnum

from common.constants import DEFAULT_MAX_CLIENTS

from server.network.connection import Connection


# ==================================================
# 1. CONNECTION ADMISSION RESULT
# ==================================================

class AdmissionResult(StrEnum):
    """Result of registering a TCP connection."""

    ACCEPTED = "ACCEPTED"
    FULL = "FULL"
    DUPLICATE = "DUPLICATE"
    CLOSED = "CLOSED"
    STOPPING = "STOPPING"


# ==================================================
# 2. CONNECTION MANAGER
# ==================================================

class ConnectionManager:
    """Thread-safe registry of admitted connections."""

    def __init__(
        self,
        max_clients: int = DEFAULT_MAX_CLIENTS,
    ) -> None:

        if type(max_clients) is not int or max_clients < 1:
            raise ValueError(
                "Max clients must be a positive integer."
            )

        self._max_clients = max_clients

        self._connections: dict[str, Connection] = {}

        self._lock = threading.Lock()

        self._accepting = True

    # ==============================================
    # 3. PROPERTIES
    # ==============================================

    @property
    def max_clients(self) -> int:
        """Return configured client limit."""

        return self._max_clients

    @property
    def count(self) -> int:
        """Return number of registered connections."""

        with self._lock:
            return len(self._connections)

    @property
    def is_full(self) -> bool:
        """Check whether the registry is full."""

        with self._lock:
            return (
                len(self._connections)
                >= self._max_clients
            )

    @property
    def is_accepting(self) -> bool:
        """Check whether new connections are allowed."""

        with self._lock:
            return self._accepting

    # ==============================================
    # 4. CONNECTION ADMISSION
    # ==============================================

    def register(
        self,
        connection: Connection,
    ) -> AdmissionResult:
        """Atomically check and register a connection."""

        with self._lock:

            if not self._accepting:
                return AdmissionResult.STOPPING

            if connection.is_closed:
                return AdmissionResult.CLOSED

            if connection.connection_id in self._connections:
                return AdmissionResult.DUPLICATE

            if len(self._connections) >= self._max_clients:
                return AdmissionResult.FULL

            self._connections[
                connection.connection_id
            ] = connection

            return AdmissionResult.ACCEPTED

    # ==============================================
    # 5. CONNECTION LOOKUP
    # ==============================================

    def get(
        self,
        connection_id: str,
    ) -> Connection | None:
        """Find a connection by its unique identifier."""

        with self._lock:
            return self._connections.get(
                connection_id
            )

    # ==============================================
    # 6. CONNECTION REMOVAL
    # ==============================================

    def remove(
        self,
        connection_id: str,
    ) -> Connection | None:
        """
        Remove a connection whose closure has begun.

        The lifecycle owner is responsible for completing
        socket shutdown and worker cleanup.
        """

        with self._lock:

            connection = self._connections.get(
                connection_id
            )

            if connection is None:
                return None

            if not connection.is_closed:
                raise RuntimeError(
                    "Close connection before removing it."
                )

            return self._connections.pop(
                connection_id
            )

    # ==============================================
    # 7. CONNECTION SNAPSHOT
    # ==============================================

    def snapshot(self) -> tuple[Connection, ...]:
        """Return a stable snapshot of registry membership."""

        with self._lock:
            return tuple(
                self._connections.values()
            )

    # ==============================================
    # 8. STOP ADMISSION
    # ==============================================

    def stop_accepting(self) -> None:
        """Permanently stop admitting new connections."""

        with self._lock:
            self._accepting = False

    # ==============================================
    # 9. SERVER SHUTDOWN
    # ==============================================

    def close_all(
        self,
        reason: str = "Server shutdown",
    ) -> int:
        """
        Stop admission and initiate connection closure.

        Return the number of newly initiated closures.

        Registry removal is handled by the lifecycle owner
        after connection and worker cleanup.
        """

        with self._lock:

            self._accepting = False

            connections = tuple(
                self._connections.values()
            )

        closed_count = 0

        # Never perform socket I/O under registry lock.
        for connection in connections:

            if connection.close(reason):
                closed_count += 1

        return closed_count
