
"""
LTM15 - VietType Race.

Dedicated TCP send worker.
Author: Nguyen

Responsibilities:
- Consume outbound frames in FIFO order.
- Perform socket writes.
- Close the connection on transport failure.
- Release pending outbound frames during shutdown.
"""

import logging
import socket
import threading

from queue import Empty
from typing import Final

from server.network.connection import Connection, FinalFrame


LOGGER = logging.getLogger(__name__)

QUEUE_POLL_SECONDS: Final[float] = 0.1


class SendWorker(threading.Thread):
    """Single outbound writer for a TCP connection."""

    def __init__(
        self,
        connection: Connection,
    ) -> None:

        super().__init__(
            name=f"send-{connection.connection_id[:8]}",
            daemon=False,
        )

        self.connection = connection

    # ==============================================
    # 1. SEND LOOP
    # ==============================================

    def run(self) -> None:
        """Consume outbound frames until closure."""

        connection = self.connection

        close_reason = "Send worker stopped"

        try:

            while not connection.is_closed:

                try:

                    frame = connection.send_queue.get(
                        timeout=QUEUE_POLL_SECONDS
                    )

                except Empty:
                    continue

                try:

                    # The connection may have closed
                    # while the worker was waiting.
                    if connection.is_closed:
                        break

                    if connection.send_drain_expired:
                        close_reason = "Final send deadline exceeded"
                        break

                    if isinstance(frame, FinalFrame):
                        connection.sock.sendall(frame.payload)
                        close_reason = frame.reason
                        break

                    connection.sock.sendall(frame)

                finally:

                    connection.send_queue.task_done()

        except socket.timeout:

            close_reason = "Send timeout"

            LOGGER.warning(
                "Send timeout: connection=%s",
                connection.connection_id,
            )

        except OSError:

            close_reason = "Socket send failed"

            if not connection.is_closed:

                LOGGER.warning(
                    "Socket send failed: connection=%s",
                    connection.connection_id,
                )

        except Exception:

            close_reason = "Unexpected send worker error"

            LOGGER.exception(
                "Unexpected send worker error: connection=%s",
                connection.connection_id,
            )

        finally:

            connection.close(close_reason)

            self._discard_pending_frames()

            LOGGER.debug(
                "Send worker stopped: connection=%s",
                connection.connection_id,
            )

    # ==============================================
    # 2. QUEUE CLEANUP
    # ==============================================

    def _discard_pending_frames(self) -> int:
        """Discard unsent frames after connection closure."""

        discarded = 0

        while True:

            try:

                self.connection.send_queue.get_nowait()

            except Empty:
                return discarded

            else:

                self.connection.send_queue.task_done()

                discarded += 1
