
"""
LTM15 - VietType Race.

Client TCP send worker.
Author: Nguyen

Responsibilities:
- Maintain a bounded outgoing queue.
- Send TCP frames in FIFO order.
- Prevent blocking the application thread.
- Close the transport on send failure.
- Release pending frames during shutdown.
"""

import logging
import socket
import threading

from enum import StrEnum
from queue import Empty, Full, Queue
from typing import Final

from common.constants import (
    DEFAULT_SEND_QUEUE_CAPACITY,
    FRAME_DELIMITER,
    MAX_TCP_FRAME_BYTES,
)

from client.network.network_client import (
    NetworkClient,
)


LOGGER = logging.getLogger(__name__)

QUEUE_POLL_SECONDS: Final[float] = 0.1


# ==================================================
# 1. SUBMISSION RESULT
# ==================================================

class SubmitResult(StrEnum):
    """Result of submitting an outgoing frame."""

    ACCEPTED = "ACCEPTED"
    FULL = "FULL"
    CLOSED = "CLOSED"


# ==================================================
# 2. CLIENT SEND WORKER
# ==================================================

class ClientSendWorker(threading.Thread):
    """
    Single writer for a connected NetworkClient.

    Only this worker should send TCP frames
    after the worker has been started.

    ACCEPTED means queued, not delivered.
    """

    def __init__(
        self,
        client: NetworkClient,
        queue_capacity: int = (
            DEFAULT_SEND_QUEUE_CAPACITY
        ),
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
            name="client-send-worker",
            daemon=False,
        )

        self.client = client

        self._queue: Queue[bytes] = Queue(
            maxsize=queue_capacity
        )

        self._stop_event = threading.Event()

        self._submit_lock = threading.Lock()

        self._failure: Exception | None = None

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
        """Return the approximate queued frame count."""

        return self._queue.qsize()

    @property
    def failure(self) -> Exception | None:
        """Read after the worker has terminated."""

        return self._failure

    # ==============================================
    # 4. FRAME VALIDATION
    # ==============================================

    @staticmethod
    def _validate_frame(frame: bytes) -> None:
        """
        Validate TCP framing only.

        Protocol encoding and payload validation
        remain the caller's responsibility.
        """

        if type(frame) is not bytes:

            raise ValueError(
                "Frame must be bytes."
            )

        if not frame.endswith(FRAME_DELIMITER):

            raise ValueError(
                "Frame must end with LF."
            )

        body = frame[:-1]

        if not body:

            raise ValueError(
                "Frame body cannot be empty."
            )

        if len(body) > MAX_TCP_FRAME_BYTES:

            raise ValueError(
                "Frame exceeds the size limit."
            )

        if (
            b"\n" in body
            or b"\r" in body
        ):

            raise ValueError(
                "Frame contains invalid delimiters."
            )

    # ==============================================
    # 5. NON-BLOCKING FRAME SUBMISSION
    # ==============================================

    def submit(
        self,
        frame: bytes,
    ) -> SubmitResult:
        """
        Attempt to enqueue one encoded TCP frame.

        Never wait for a free queue slot.
        """

        self._validate_frame(frame)

        with self._submit_lock:

            if (
                self.is_stopping
                or not self.client.is_connected
            ):

                return SubmitResult.CLOSED

            try:

                self._queue.put_nowait(frame)

            except Full:

                return SubmitResult.FULL

            return SubmitResult.ACCEPTED

    # ==============================================
    # 6. DISCARD PENDING FRAMES
    # ==============================================

    def _discard_pending_frames(self) -> None:

        while True:

            try:

                self._queue.get_nowait()

            except Empty:

                return

            else:

                self._queue.task_done()

    # ==============================================
    # 7. REQUEST SHUTDOWN
    # ==============================================

    def stop(self) -> None:
        """
        Stop accepting frames and close transport.

        This is not a graceful queue flush.
        Pending frames may be discarded.
        """

        with self._submit_lock:

            self._stop_event.set()

        # Do not hold the submission lock
        # during socket shutdown.

        try:

            self.client.close()

        finally:

            self._discard_pending_frames()

    # ==============================================
    # 8. SEND WORKER LOOP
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

                try:

                    frame = self._queue.get(
                        timeout=QUEUE_POLL_SECONDS
                    )

                except Empty:

                    continue

                try:

                    if (
                        self.is_stopping
                        or not self.client.is_connected
                    ):

                        break

                    # Only this thread writes to
                    # the connected TCP socket.

                    sock.sendall(frame)

                finally:

                    self._queue.task_done()

        except socket.timeout as error:

            if (
                not self.is_stopping
                and not self.client.is_closed
            ):

                self._failure = error

                LOGGER.warning(
                    "Client send timed out"
                )

        except OSError as error:

            if (
                not self.is_stopping
                and not self.client.is_closed
            ):

                self._failure = error

                LOGGER.warning(
                    "Client socket send failed: %s",
                    type(error).__name__,
                )

        except Exception as error:

            if (
                not self.is_stopping
                and not self.client.is_closed
            ):

                self._failure = error

                LOGGER.exception(
                    "Unexpected client send worker error"
                )

        finally:

            self.stop()

            LOGGER.debug(
                "Client send worker stopped"
            )
