
"""
LTM15 - VietType Race.

TCP connection resource management.
Author: Nguyen
"""

import socket
import threading
import time
import uuid

from dataclasses import dataclass
from enum import StrEnum
from queue import Full, Queue

from common.constants import DEFAULT_SEND_QUEUE_CAPACITY, DEFAULT_SEND_TIMEOUT_SECONDS
from common.protocol import FrameBuffer


class EnqueueResult(StrEnum):
    """Result of adding a frame to the send queue."""

    ACCEPTED = "ACCEPTED"
    FULL = "FULL"
    CLOSED = "CLOSED"


@dataclass(frozen=True, slots=True)
class FinalFrame:
    """The last frame the writer may send before it closes the socket."""

    payload: bytes
    reason: str


class Connection:
    """Represent one accepted TCP connection."""

    def __init__(
        self,
        sock: socket.socket,
        address: tuple[str, int],
        *,
        queue_capacity: int = DEFAULT_SEND_QUEUE_CAPACITY,
    ) -> None:

        if type(queue_capacity) is not int or queue_capacity < 1:
            raise ValueError(
                "Queue capacity must be a positive integer."
            )

        # Unique identity of this connection.
        self.connection_id = uuid.uuid4().hex

        # Network resources.
        self.sock = sock
        self.address = address

        # Connection creation time.
        self.connected_at = time.monotonic()

        # Owned exclusively by the receive worker.
        self.frame_buffer = FrameBuffer()

        # Outbound frames for the send worker.
        self.send_queue: Queue[bytes | FinalFrame] = Queue(
            maxsize=queue_capacity
        )

        # Thread-safe lifecycle management.
        self.closed_event = threading.Event()
        self._close_lock = threading.Lock()
        self._close_reason: str | None = None
        self._drain_deadline: float | None = None

    @property
    def is_closed(self) -> bool:
        """Check whether connection closure has begun."""

        return self.closed_event.is_set()

    @property
    def close_reason(self) -> str | None:
        """Return the first recorded closure reason."""

        with self._close_lock:
            return self._close_reason

    @property
    def send_drain_expired(self) -> bool:
        with self._close_lock:
            deadline = self._drain_deadline
        return deadline is not None and time.monotonic() >= deadline

    def enqueue(
        self,
        frame: bytes,
        *,
        close_after: str | None = None,
    ) -> EnqueueResult:
        """Queue a frame without blocking. A final frame seals the queue."""

        if not isinstance(frame, bytes) or not frame:
            raise ValueError(
                "Expected a non-empty encoded frame."
            )

        with self._close_lock:

            if self.is_closed or self._drain_deadline is not None:
                return EnqueueResult.CLOSED

            try:
                item = frame if close_after is None else FinalFrame(frame, close_after)
                self.send_queue.put_nowait(item)

            except Full:
                return EnqueueResult.FULL

            if close_after is not None:
                self._drain_deadline = time.monotonic() + DEFAULT_SEND_TIMEOUT_SECONDS

            return EnqueueResult.ACCEPTED

    def close(
        self,
        reason: str = "Connection closed",
    ) -> bool:
        """
        Initiate socket shutdown exactly once.

        Return True for the first caller.
        Return False if closure has already begun.
        """

        with self._close_lock:

            if self.is_closed:
                return False

            self._close_reason = reason
            self.closed_event.set()

        # Never perform socket I/O while holding the lock.

        try:
            self.sock.shutdown(socket.SHUT_RDWR)

        except OSError:
            pass

        finally:
            try:
                self.sock.close()
            except OSError:
                pass

        return True
