
"""
LTM15 - VietType Race.

Dedicated TCP receive worker.
Author: Nguyen

Responsibilities:
- Read incoming TCP bytes.
- Reconstruct complete protocol frames.
- Decode and validate client messages.
- Forward messages to the application layer.
- Release receive resources on shutdown.
"""

import logging
import socket
import threading

from collections.abc import Callable
from typing import Final, Literal

from common.protocol import (
    DecodedMessage,
    LineTooLong,
    ProtocolError,
    decode_message,
)

from common.validators import (
    ValidationError,
    validate_client_payload,
)

from server.network.connection import Connection


LOGGER = logging.getLogger(__name__)

RECV_CHUNK_SIZE: Final[int] = 4096


# ==================================================
# 1. CALLBACK CONTRACTS
# ==================================================

MessageHandler = Callable[
    [Connection, DecodedMessage],
    Literal[False] | None,
]
# False means the application has accepted the last input and owns closure.

ErrorHandler = Callable[
    [Connection, ProtocolError | ValidationError],
    None,
]


# ==================================================
# 2. RECEIVE WORKER
# ==================================================

class ReceiveWorker(threading.Thread):
    """Single inbound reader for a TCP connection."""

    def __init__(
        self,
        connection: Connection,
        on_message: MessageHandler,
        on_error: ErrorHandler,
    ) -> None:

        super().__init__(
            name=f"recv-{connection.connection_id[:8]}",
            daemon=False,
        )

        self.connection = connection
        self.on_message = on_message
        self.on_error = on_error

    # ==============================================
    # 3. RECEIVE LOOP
    # ==============================================

    def run(self) -> None:
        """Read and process incoming TCP frames."""

        connection = self.connection

        close_reason = "Receive worker stopped"
        close_on_exit = True

        try:

            while not connection.is_closed:

                try:

                    chunk = connection.sock.recv(
                        RECV_CHUNK_SIZE
                    )

                except socket.timeout:

                    # A receive timeout does not
                    # automatically mean disconnection.
                    continue

                except OSError:

                    close_reason = "Socket receive failed"

                    if not connection.is_closed:

                        LOGGER.warning(
                            "Socket receive failed: "
                            "connection=%s",
                            connection.connection_id,
                        )

                    break

                if not chunk:

                    close_reason = "Peer disconnected"

                    break

                if connection.is_closed:
                    break

                # Process frames one at a time.
                # Do not convert feed() into a list.
                try:

                    for frame in (
                        connection.frame_buffer.feed(chunk)
                    ):

                        if connection.is_closed:
                            break

                        if self._process_frame(frame) is False:
                            close_on_exit = False
                            return

                        if connection.is_closed:
                            break

                except LineTooLong as error:

                    close_reason = "TCP frame too large"

                    self.on_error(
                        connection,
                        error,
                    )

                    break

        except Exception:

            close_reason = (
                "Unexpected receive worker error"
            )

            LOGGER.exception(
                "Unexpected receive worker error: "
                "connection=%s",
                connection.connection_id,
            )

        finally:

            discarded = connection.frame_buffer.finish()

            if discarded:

                LOGGER.debug(
                    "Discarded %d incomplete bytes: "
                    "connection=%s",
                    discarded,
                    connection.connection_id,
                )

                if close_reason == "Peer disconnected":

                    close_reason = (
                        "Incomplete TCP frame at EOF"
                    )

            if close_on_exit:
                connection.close(close_reason)

            LOGGER.debug(
                "Receive worker stopped: connection=%s",
                connection.connection_id,
            )

    # ==============================================
    # 4. PROCESS ONE COMPLETE FRAME
    # ==============================================

    def _process_frame(
        self,
        frame: bytes,
    ) -> Literal[False] | None:
        """Decode, validate and forward one frame."""

        connection = self.connection

        try:

            message = decode_message(
                frame,
                from_client=True,
            )

            validate_client_payload(
                message.command,
                message.payload,
            )

        except (ProtocolError, ValidationError) as error:

            self.on_error(
                connection,
                error,
            )

            return

        return self.on_message(
            connection,
            message,
        )
