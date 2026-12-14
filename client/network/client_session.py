
"""
LTM15 - VietType Race.

Integrated client network session.
Author: Nguyen

Responsibilities:
- Own one TCP transport and its network workers.
- Perform the HELLO protocol handshake.
- Validate and submit client commands.
- Correlate responses with pending requests.
- Deliver server events to the application.
- Handle timeouts and connection shutdown.
"""

import threading
import time

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from common.commands import (
    ClientCommand,
    ServerMessage,
    requires_request_id,
)

from common.constants import (
    PROTOCOL_VERSION,
    DEFAULT_HELLO_TIMEOUT_SECONDS,
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_SEND_TIMEOUT_SECONDS,
    DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
)

from common.protocol import (
    DecodedMessage,
    encode_message,
)

from common.validators import (
    validate_client_payload,
)

from client.network.network_client import (
    NetworkClient,
    TransportState,
)

from client.network.send_worker import (
    ClientSendWorker,
    SubmitResult,
)

from client.network.receive_worker import (
    ClientReceiveWorker,
)

from client.network.request_tracker import (
    PendingRequest,
    RequestResult,
    RequestStatus,
    RequestTracker,
    ResponseCorrelationError,
)


DEFAULT_REQUEST_TIMEOUT: Final[float] = 5.0

DEFAULT_POLL_LIMIT: Final[int] = 64

HELLO_POLL_INTERVAL: Final[float] = 0.01


# ==================================================
# 1. SESSION ERRORS
# ==================================================

class HandshakeError(ConnectionError):
    """The VTRP HELLO handshake failed."""


class RequestSubmissionError(RuntimeError):
    """An encoded request could not be queued."""

    def __init__(
        self,
        result: SubmitResult,
    ) -> None:

        self.result = result

        super().__init__(
            f"Request submission failed: {result.value}"
        )


# ==================================================
# 2. POLL RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class PollBatch:
    """
    Messages and terminal request results.

    Items preserve their processing order.

    A raw DecodedMessage represents either
    a server event or an unmatched response.
    """

    items: tuple[
        RequestResult | DecodedMessage,
        ...,
    ]

    disconnected: bool = False

    failure: Exception | None = None


# ==================================================
# 3. CLIENT SESSION
# ==================================================

class ClientSession:
    """
    High-level client network interface.

    One instance represents one TCP connection.

    Public lifecycle methods must be called
    sequentially by the application owner.

    connect() and close() may block.
    poll() does not wait for network messages.

    Do not call connect() on the Tkinter
    main thread.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        connect_timeout: float = (
            DEFAULT_CONNECT_TIMEOUT_SECONDS
        ),
        io_timeout: float = (
            DEFAULT_SEND_TIMEOUT_SECONDS
        ),
        pending_capacity: int = 32,
    ) -> None:

        self._transport = NetworkClient(
            host=host,
            port=port,
            connect_timeout=connect_timeout,
            io_timeout=io_timeout,
        )

        self._tracker = RequestTracker(
            capacity=pending_capacity
        )

        self._sender: (
            ClientSendWorker | None
        ) = None

        self._receiver: (
            ClientReceiveWorker | None
        ) = None

        self._negotiated = False

        self._ended = False

        self._failure: Exception | None = None

        self._observer_lock = threading.Lock()
        self._event_observer: Callable[[DecodedMessage], None] | None = None
        self._event_observers: list[Callable[[DecodedMessage], None]] = []

    def add_event_observer(
        self,
        observer: Callable[[DecodedMessage], None],
    ) -> None:
        """Subscribe an observer notified on every forwarded server event."""
        with self._observer_lock:
            if observer not in self._event_observers:
                self._event_observers.append(observer)

    def remove_event_observer(
        self,
        observer: Callable[[DecodedMessage], None],
    ) -> None:
        """Unsubscribe a previously registered server event observer."""
        with self._observer_lock:
            try:
                self._event_observers.remove(observer)
            except ValueError:
                pass

    def set_event_observer(
        self,
        observer: Callable[[DecodedMessage], None] | None,
    ) -> None:
        """Register or clear a legacy single observer notified on server events."""
        with self._observer_lock:
            self._event_observer = observer

    def _notify_event_observers(self, message: DecodedMessage) -> None:
        with self._observer_lock:
            observers: list[Callable[[DecodedMessage], None]] = []
            if self._event_observer is not None:
                observers.append(self._event_observer)
            for observer in self._event_observers:
                if observer not in observers:
                    observers.append(observer)
        for observer in observers:
            observer(message)

    # ==============================================
    # 4. PUBLIC PROPERTIES
    # ==============================================

    @property
    def endpoint(self) -> tuple[str, int]:

        return self._transport.endpoint

    @property
    def is_ready(self) -> bool:

        return (
            self._negotiated
            and not self._ended
            and self._transport.is_connected
        )

    @property
    def is_closed(self) -> bool:

        return self._transport.is_closed

    @property
    def pending_count(self) -> int:

        return self._tracker.pending_count

    def _require_ready(self) -> None:

        if not self.is_ready:

            raise RuntimeError(
                "Client session is not ready."
            )

    # ==============================================
    # 5. ESTABLISH CONNECTION AND HELLO
    # ==============================================

    def connect(
        self,
        *,
        hello_timeout: float = (
            DEFAULT_HELLO_TIMEOUT_SECONDS
        ),
    ) -> RequestResult:
        """
        Connect TCP and complete VTRP negotiation.

        Return the successful HELLO result.

        Close all resources if startup fails.
        """

        if (
            self._ended
            or self._transport.state
            is not TransportState.NEW
        ):

            raise RuntimeError(
                "ClientSession cannot be restarted."
            )

        try:

            self._transport.connect()

            self._sender = ClientSendWorker(
                self._transport
            )

            self._receiver = ClientReceiveWorker(
                self._transport,
                on_ping=self._reply_to_ping,
            )

            # Start the reader before sending HELLO.

            self._receiver.start()

            self._sender.start()

            request = self._queue_request(
                ClientCommand.HELLO,
                {
                    "version": PROTOCOL_VERSION,
                },
                timeout=hello_timeout,
            )

            result = self._wait_for_hello(
                request
            )

            self._negotiated = True

            return result

        except BaseException:

            self.close()

            raise

    # ==============================================
    # 6. HELLO HANDSHAKE
    # ==============================================

    def _wait_for_hello(
        self,
        request: PendingRequest,
    ) -> RequestResult:

        receiver = self._receiver

        if receiver is None:

            raise RuntimeError(
                "Receive worker not initialized."
            )

        while True:

            message = receiver.read_nowait()

            if message is not None:

                result = self._tracker.resolve(
                    message
                )

                if (
                    result is None
                    or result.request.request_id
                    != request.request_id
                ):

                    raise HandshakeError(
                        "Unexpected message "
                        "during HELLO."
                    )

                if (
                    result.status
                    is RequestStatus.TIMEOUT
                ):

                    raise TimeoutError(
                        "HELLO request timed out."
                    )

                if not result.succeeded:

                    raise HandshakeError(
                        "Server rejected HELLO."
                    )

                response = result.response

                if response is None:

                    raise HandshakeError(
                        "HELLO response missing."
                    )

                data = response.payload.get(
                    "data"
                )

                if (
                    not isinstance(data, dict)
                    or data.get("version")
                    != PROTOCOL_VERSION
                ):

                    raise HandshakeError(
                        "Incompatible protocol version."
                    )

                if not self._transport.is_connected:

                    raise ConnectionError(
                        "Connection closed during HELLO."
                    )

                return result

            if self._transport.is_closed:

                raise ConnectionError(
                    "Connection closed during HELLO."
                )

            expired = self._tracker.expire()

            if expired:

                raise TimeoutError(
                    "HELLO request timed out."
                )

            remaining = (
                request.deadline
                - time.monotonic()
            )

            if remaining <= 0:

                raise TimeoutError(
                    "HELLO request timed out."
                )

            time.sleep(
                min(
                    HELLO_POLL_INTERVAL,
                    remaining,
                )
            )

    # ==============================================
    # 7. PREPARE AND QUEUE A REQUEST
    # ==============================================

    @staticmethod
    def _copy_payload(
        payload: dict[str, object],
    ) -> dict[str, object]:

        if not isinstance(payload, dict):

            raise ValueError(
                "Payload must be a dictionary."
            )

        if "req_id" in payload:

            raise ValueError(
                "req_id is managed by ClientSession."
            )

        return dict(payload)

    def _queue_request(
        self,
        command: ClientCommand,
        payload: dict[str, object],
        *,
        timeout: float,
    ) -> PendingRequest:

        sender = self._sender

        if sender is None:

            raise RuntimeError(
                "Send worker not initialized."
            )

        body = self._copy_payload(
            payload
        )

        request = self._tracker.register(
            command,
            timeout=timeout,
        )

        try:

            body["req_id"] = request.request_id

            validate_client_payload(
                command,
                body,
            )

            frame = encode_message(
                command,
                body,
            )

            result = sender.submit(
                frame
            )

            if result is not SubmitResult.ACCEPTED:

                raise RequestSubmissionError(
                    result
                )

            return request

        except BaseException:

            # Do not leave an unsent request
            # inside the pending dictionary.

            self._tracker.cancel(
                request.request_id
            )

            raise

    # ==============================================
    # 8. SEND APPLICATION REQUEST
    # ==============================================

    def send_request(
        self,
        command: ClientCommand,
        payload: dict[str, object],
        *,
        timeout: float = (
            DEFAULT_REQUEST_TIMEOUT
        ),
    ) -> PendingRequest:
        """
        Validate and enqueue a tracked request.

        The returned request is pending,
        not a successful server result.
        """

        self._require_ready()

        if not isinstance(
            command,
            ClientCommand,
        ):

            raise ValueError(
                "Invalid client command."
            )

        if command is ClientCommand.HELLO:

            raise ValueError(
                "HELLO is managed by connect()."
            )

        if not requires_request_id(command):

            raise ValueError(
                "Use send_one_way() for this command."
            )

        return self._queue_request(
            command,
            payload,
            timeout=timeout,
        )

    # ==============================================
    # 9. SEND ONE-WAY COMMAND
    # ==============================================

    def _reply_to_ping(self, ping_id: str) -> None:
        """Enqueue PONG from the receive worker without involving poll()."""
        sender = self._sender
        if sender is None:
            raise RuntimeError("Send worker not initialized.")
        result = sender.submit(encode_message(ClientCommand.PONG, {"ping_id": ping_id}))
        if result is not SubmitResult.ACCEPTED:
            raise RequestSubmissionError(result)

    def send_one_way(
        self,
        command: ClientCommand,
        payload: dict[str, object],
    ) -> SubmitResult:
        """Send PROGRESS or PONG without req_id."""

        self._require_ready()

        if not isinstance(
            command,
            ClientCommand,
        ):

            raise ValueError(
                "Invalid client command."
            )

        if requires_request_id(command):

            raise ValueError(
                "Use send_request() for this command."
            )

        body = self._copy_payload(
            payload
        )

        validate_client_payload(
            command,
            body,
        )

        frame = encode_message(
            command,
            body,
        )

        sender = self._sender

        if sender is None:

            raise RuntimeError(
                "Send worker not initialized."
            )

        return sender.submit(frame)

    # ==============================================
    # 10. POLL NETWORK RESULTS
    # ==============================================

    def poll(
        self,
        max_messages: int = DEFAULT_POLL_LIMIT,
    ) -> PollBatch:
        """
        Process a bounded batch of received messages.

        Does not wait for socket I/O or join workers.

        Also collects request timeout outcomes.
        """

        if (
            type(max_messages) is not int
            or max_messages <= 0
        ):

            raise ValueError(
                "max_messages must be positive."
            )

        if self._ended:

            return PollBatch(
                items=(),
                disconnected=True,
                failure=self._failure,
            )

        if not self._negotiated:

            raise RuntimeError(
                "Client session has not negotiated."
            )

        receiver = self._receiver

        if receiver is None:

            raise RuntimeError(
                "Receive worker not initialized."
            )

        items: list[
            RequestResult | DecodedMessage
        ] = []

        # Process messages in receive order.

        for _ in range(max_messages):

            message = receiver.read_nowait()

            if message is None:

                break

            try:

                result = self._tracker.resolve(
                    message
                )

            except ResponseCorrelationError as error:

                # A mismatched response indicates
                # a protocol-level inconsistency.

                self._failure = error

                items.extend(
                    self._finish()
                )

                return PollBatch(
                    items=tuple(items),
                    disconnected=True,
                    failure=self._failure,
                )

            if result is None:

                # Forward events and unmatched
                # responses to the application.

                items.append(message)
                if isinstance(message, DecodedMessage):
                    self._notify_event_observers(message)

            else:

                items.append(result)

        # Process already received messages before
        # reporting a remote connection shutdown.

        if (
            self._transport.is_closed
            and not receiver.is_alive()
            and receiver.pending_count == 0
        ):

            sender = self._sender

            self._failure = (
                receiver.failure
                or (
                    sender.failure
                    if sender is not None
                    else None
                )
            )

            items.extend(
                self._finish()
            )

        else:

            items.extend(
                self._tracker.expire()
            )

        return PollBatch(
            items=tuple(items),
            disconnected=self._ended,
            failure=self._failure,
        )

    # ==============================================
    # 11. MARK SESSION AS TERMINATED
    # ==============================================

    def _finish(
        self,
    ) -> tuple[RequestResult, ...]:

        self._ended = True

        self._transport.close()

        return self._tracker.cancel_all()

    # ==============================================
    # 12. CLOSE AND JOIN NETWORK WORKERS
    # ==============================================

    def close(
        self,
    ) -> tuple[RequestResult, ...]:
        """
        Close the transport and join both workers.

        Return cancellation results for outstanding
        requests.

        Explicit close does not process unread
        incoming messages.
        """

        cancelled = self._finish()

        workers = (
            self._sender,
            self._receiver,
        )

        for worker in workers:

            if worker is not None:

                worker.stop()

        deadline = (
            time.monotonic()
            + DEFAULT_SHUTDOWN_TIMEOUT_SECONDS
        )

        for worker in workers:

            if (
                worker is None
                or worker.ident is None
            ):

                continue

            if worker is threading.current_thread():

                raise RuntimeError(
                    "Cannot join current worker."
                )

            remaining = max(
                0.0,
                deadline - time.monotonic(),
            )

            worker.join(
                timeout=remaining
            )

        active = [
            worker.name
            for worker in workers
            if (
                worker is not None
                and worker.is_alive()
            )
        ]

        if active:

            raise RuntimeError(
                "Client shutdown timed out: "
                + ", ".join(active)
            )

        return cancelled
