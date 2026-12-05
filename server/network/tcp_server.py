
"""
LTM15 - VietType Race.

TCP listener and connection lifecycle management.
Author: Nguyen
"""

import logging
import socket
import threading
import time

from collections.abc import Callable
from typing import Final

from common.constants import (
    DEFAULT_SEND_TIMEOUT_SECONDS,
    DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
)

from server.config import ServerConfig

from server.network.connection import Connection

from server.network.connection_manager import (
    AdmissionResult,
    ConnectionManager,
)

from server.network.receive_worker import (
    ErrorHandler,
    MessageHandler,
    ReceiveWorker,
)

from server.network.send_worker import SendWorker


LOGGER = logging.getLogger(__name__)

ACCEPT_TIMEOUT_SECONDS: Final[float] = 0.2


class TCPServer:
    """Concurrent IPv4 TCP server."""

    def __init__(
        self,
        config: ServerConfig,
        on_message: MessageHandler,
        on_error: ErrorHandler,
        *,
        on_connected: Callable[[Connection], bool] | None = None,
        on_disconnected: Callable[[Connection], None] | None = None,
    ) -> None:

        self.config = config

        self.on_message = on_message
        self.on_error = on_error
        self._on_connected = on_connected
        self._on_disconnected = on_disconnected

        self.manager = ConnectionManager(
            max_clients=config.max_clients
        )

        self.ready = threading.Event()

        self.bound_address: tuple[str, int] | None = None

        self._stop_event = threading.Event()

        self._start_lock = threading.Lock()
        self._started = False

        # Owned exclusively by the listener thread.
        self._workers: dict[
            str,
            tuple[Connection, SendWorker, ReceiveWorker],
        ] = {}

    # ==============================================
    # 1. SERVER STATE
    # ==============================================

    @property
    def is_stopping(self) -> bool:
        return self._stop_event.is_set()

    # ==============================================
    # 2. MAIN SERVER LOOP
    # ==============================================

    def serve_forever(self) -> None:
        """Bind, listen and admit incoming clients."""

        with self._start_lock:

            if self._started:
                raise RuntimeError(
                    "TCPServer cannot be restarted."
                )

            self._started = True

        try:

            if self.is_stopping:
                return

            with socket.socket(
                socket.AF_INET,
                socket.SOCK_STREAM,
            ) as listener:

                listener.bind(
                    (
                        self.config.host,
                        self.config.port,
                    )
                )

                listener.listen()

                listener.settimeout(
                    ACCEPT_TIMEOUT_SECONDS
                )

                self.bound_address = (
                    listener.getsockname()
                )

                LOGGER.info(
                    "TCP server listening on %s:%d",
                    *self.bound_address,
                )

                self.ready.set()

                while not self.is_stopping:

                    self._reap_finished()

                    try:

                        sock, address = listener.accept()

                    except socket.timeout:
                        continue

                    if self.is_stopping:

                        sock.close()

                        break

                    self._reap_finished()

                    self._start_connection(
                        sock,
                        address,
                    )

        finally:

            self.stop()

            self._shutdown_workers()

            LOGGER.info("TCP server stopped")

    # ==============================================
    # 3. CONNECTION ADMISSION
    # ==============================================

    def _start_connection(
        self,
        sock: socket.socket,
        address: tuple[str, int],
    ) -> None:
        """Admit a connection and start its workers."""

        try:

            sock.settimeout(
                DEFAULT_SEND_TIMEOUT_SECONDS
            )

            connection = Connection(
                sock,
                address,
            )

        except Exception:

            sock.close()

            LOGGER.exception(
                "Connection initialization failed"
            )

            return

        result = self.manager.register(
            connection
        )

        if result is not AdmissionResult.ACCEPTED:

            LOGGER.info(
                "Connection rejected: address=%s, reason=%s",
                address,
                result.value,
            )

            connection.close(
                f"Admission rejected: {result.value}"
            )

            return

        try:

            sender = SendWorker(connection)

            receiver = ReceiveWorker(
                connection,
                self.on_message,
                self.on_error,
            )

            # Publish admission before either I/O worker can observe traffic.
            if self._on_connected is not None and not self._on_connected(connection):
                connection.close("Application admission rejected")
                self.manager.remove(connection.connection_id)
                return

            self._workers[
                connection.connection_id
            ] = (
                connection,
                sender,
                receiver,
            )

            sender.start()

            receiver.start()

            LOGGER.info(
                "Client connected: id=%s, address=%s, total=%d",
                connection.connection_id,
                address,
                self.manager.count,
            )

        except Exception:

            connection.close(
                "Worker startup failed"
            )

            if connection.connection_id not in self._workers:

                self.manager.remove(
                    connection.connection_id
                )

            LOGGER.exception(
                "Worker startup failed: id=%s",
                connection.connection_id,
            )

    # ==============================================
    # 4. FINISHED CONNECTION CLEANUP
    # ==============================================

    def _reap_finished(self) -> int:
        """Remove connections after both workers stop."""

        removed = 0

        for connection_id, workers in tuple(
            self._workers.items()
        ):

            connection, sender, receiver = workers

            if sender.is_alive():
                continue

            if receiver.is_alive():
                continue

            if not connection.is_closed:
                continue

            self.manager.remove(connection_id)

            del self._workers[connection_id]

            if self._on_disconnected is not None:
                self._on_disconnected(connection)

            removed += 1

            LOGGER.info(
                "Client removed: id=%s, reason=%s, total=%d",
                connection_id,
                connection.close_reason,
                self.manager.count,
            )

        return removed

    # ==============================================
    # 5. STOP REQUEST
    # ==============================================

    def stop(self) -> None:
        """Request shutdown without waiting for workers."""

        self._stop_event.set()

        self.manager.stop_accepting()

    # ==============================================
    # 6. SHUTDOWN AND WORKER CLEANUP
    # ==============================================

    def _shutdown_workers(self) -> None:
        """Close connections and wait for their workers."""

        deadline = (
            time.monotonic()
            + DEFAULT_SHUTDOWN_TIMEOUT_SECONDS
        )

        self.manager.close_all(
            "Server shutdown"
        )

        for _, sender, receiver in tuple(
            self._workers.values()
        ):

            for worker in (sender, receiver):

                if worker.ident is None:
                    continue

                remaining = max(
                    0.0,
                    deadline - time.monotonic(),
                )

                worker.join(timeout=remaining)

        self._reap_finished()

        if self._workers:

            raise RuntimeError(
                "TCP server shutdown timed out: "
                f"{len(self._workers)} connections remain."
            )
