
"""
LTM15 - VietType Race.

Client TCP receive worker.
Author: Nguyen

Responsibilities:
- Receive bytes from the TCP server.
- Reassemble complete TCP frames.
- Decode server responses and events.
- Maintain a bounded incoming queue.
- Close the transport on fatal receive errors.
"""

import logging
import socket
import threading

from collections.abc import Callable
from queue import Empty, Full, Queue
from typing import Final

from common.commands import ServerMessage
from common.error_codes import ErrorCode
from common.protocol import (
    DecodedMessage,
    FrameBuffer,
    ProtocolError,
)

from common.protocol import decode_message
from common.validators import is_identifier

from client.network.network_client import (
    NetworkClient,
)


LOGGER = logging.getLogger(__name__)

RECV_CHUNK_SIZE: Final[int] = 4096

DEFAULT_INCOMING_QUEUE_CAPACITY: Final[int] = 256


# ==================================================
# 1. RECEIVE WORKER ERRORS
# ==================================================

class IncomingQueueFullError(BufferError):
    """Incoming message queue has reached capacity."""


# ==================================================
# 2. CLIENT RECEIVE WORKER
# ==================================================

class ClientReceiveWorker(threading.Thread):
    """
    Single reader for a connected NetworkClient.

    The worker owns its FrameBuffer and incoming
    message queue, but does not own the TCP socket.

    Decoded messages remain available after shutdown.
    """

    def __init__(
        self,
        client: NetworkClient,
        queue_capacity: int = (
            DEFAULT_INCOMING_QUEUE_CAPACITY
        ),
        *,
        on_ping: Callable[[str], None] | None = None,
    ) -> None:

        if (
            type(queue_capacity) is not int
            or queue_capacity <= 0
        ):

            raise ValueError(
                "Queue capacity must be "
                "a positive integer."
            )

        if not client.is_connected:

            raise RuntimeError(
                "NetworkClient must be connected."
            )

        super().__init__(
            name="client-receive-worker",
            daemon=False,
        )

        self.client = client
        self._on_ping = on_ping

        self._queue: Queue[DecodedMessage] = Queue(
            maxsize=queue_capacity
        )

        self._frame_buffer = FrameBuffer()

        self._stop_event = threading.Event()

        self._failure: Exception | None = None

        self._peer_eof = False

    # ==============================================
    # 3. WORKER PROPERTIES
    # ==============================================

    @property
    def is_stopping(self) -> bool:

        return self._stop_event.is_set()

    @property
    def queue_capacity(self) -> int:

        return self._queue.maxsize

    @property
    def pending_count(self) -> int:
        """Return approximate queued message count."""

        return self._queue.qsize()

    @property
    def failure(self) -> Exception | None:
        """Read after the receive worker terminates."""

        return self._failure

    @property
    def peer_eof(self) -> bool:
        """Whether EOF was observed from the peer."""

        return self._peer_eof

    # ==============================================
    # 4. NON-BLOCKING MESSAGE CONSUMPTION
    # ==============================================

    def read_nowait(
        self,
    ) -> DecodedMessage | None:
        """
        Remove one decoded message from the queue.

        Return None immediately when no message
        is available.
        """

        try:

            message = self._queue.get_nowait()

        except Empty:

            return None

        self._queue.task_done()

        return message

    # ==============================================
    # 5. DECODE AND PUBLISH FRAME
    # ==============================================

    def _publish_frame(
        self,
        frame: bytes,
    ) -> None:
        """Decode one complete server frame."""

        message = decode_message(
            frame,
            from_client=False,
        )

        if message.command is ServerMessage.PING and self._on_ping is not None:
            ping_id = message.payload.get("ping_id")
            if message.payload.keys() != {"ping_id"} or not is_identifier(ping_id):
                raise ProtocolError(ErrorCode.INVALID_MESSAGE, "Invalid PING payload.")
            self._on_ping(ping_id)
            return

        try:

            self._queue.put_nowait(
                message
            )

        except Full:

            raise IncomingQueueFullError(
                "Incoming message queue is full."
            ) from None

    # ==============================================
    # 6. REQUEST SHUTDOWN
    # ==============================================

    def stop(self) -> None:
        """
        Request receive worker shutdown.

        Close the shared transport through
        NetworkClient.

        Do not discard already decoded messages.
        """

        self._stop_event.set()

        self.client.close()

    # ==============================================
    # 7. RECEIVE WORKER LOOP
    # ==============================================

    def run(self) -> None:

        try:

            if (
                self.is_stopping
                or not self.client.is_connected
            ):

                return

            sock = self.client.get_socket()

            while (
                not self.is_stopping
                and self.client.is_connected
            ):

                # ----------------------------------
                # Receive bytes from the server.
                # ----------------------------------

                try:

                    chunk = sock.recv(
                        RECV_CHUNK_SIZE
                    )

                except socket.timeout:

                    # A read timeout does not
                    # necessarily mean disconnection.

                    continue

                # Local shutdown may interrupt recv.

                if (
                    self.is_stopping
                    or self.client.is_closed
                ):

                    break

                # ----------------------------------
                # Handle peer disconnection.
                # ----------------------------------

                if not chunk:

                    self._peer_eof = True

                    if self._frame_buffer.pending_bytes:

                        raise EOFError(
                            "Incomplete TCP frame "
                            "at end of stream."
                        )

                    break

                # ----------------------------------
                # Process complete TCP frames.
                # ----------------------------------

                for frame in self._frame_buffer.feed(
                    chunk
                ):

                    if (
                        self.is_stopping
                        or self.client.is_closed
                    ):

                        break

                    self._publish_frame(frame)

        # ==========================================
        # 8. ERROR HANDLING
        # ==========================================

        except (
            ProtocolError,
            IncomingQueueFullError,
            EOFError,
            OSError,
        ) as error:

            if (
                not self.is_stopping
                and not self.client.is_closed
            ):

                self._failure = error

                LOGGER.warning(
                    "Client receive stopped: %s",
                    type(error).__name__,
                )

        except Exception as error:

            if (
                not self.is_stopping
                and not self.client.is_closed
            ):

                self._failure = error

                LOGGER.error(
                    "Unexpected receive worker error: %s",
                    type(error).__name__,
                )

        # ==========================================
        # 9. RESOURCE CLEANUP
        # ==========================================

        finally:

            self._frame_buffer.finish()

            self.stop()

            LOGGER.debug(
                "Client receive worker stopped"
            )
