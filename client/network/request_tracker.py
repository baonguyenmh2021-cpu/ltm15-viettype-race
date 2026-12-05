
"""
LTM15 - VietType Race.

Client request tracking.
Author: Nguyen

Responsibilities:
- Generate unique request identifiers.
- Track pending application requests.
- Correlate OK and ERR responses.
- Handle request timeouts and cancellation.
- Protect shared state with a lock.
"""

import math
import threading
import time

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from common.commands import (
    ClientCommand,
    ServerMessage,
    requires_request_id,
)

from common.protocol import DecodedMessage

from common.validators import is_identifier


DEFAULT_PENDING_CAPACITY: Final[int] = 32


# ==================================================
# 1. REQUEST STATUS AND ERRORS
# ==================================================

class RequestStatus(StrEnum):
    """Terminal request outcomes."""

    OK = "OK"
    ERR = "ERR"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"


class RequestTrackerFullError(BufferError):
    """Too many pending requests."""


class ResponseCorrelationError(ValueError):
    """Invalid or inconsistent response envelope."""


# ==================================================
# 2. REQUEST DATA MODELS
# ==================================================

@dataclass(frozen=True, slots=True)
class PendingRequest:
    """Metadata for a request awaiting a response."""

    request_id: str
    command: ClientCommand
    created_at: float
    deadline: float


@dataclass(frozen=True, slots=True)
class RequestResult:
    """Terminal outcome of a tracked request."""

    request: PendingRequest
    status: RequestStatus
    completed_at: float
    response: DecodedMessage | None = None

    @property
    def elapsed_seconds(self) -> float:

        return (
            self.completed_at
            - self.request.created_at
        )

    @property
    def succeeded(self) -> bool:

        return self.status is RequestStatus.OK


# ==================================================
# 3. REQUEST TRACKER
# ==================================================

class RequestTracker:
    """
    Track requests belonging to one TCP connection.

    Request identifiers are never reused within
    the lifetime of this tracker.

    Create a new tracker for each new connection.

    The tracker does not send network messages,
    retry commands, or execute application logic.
    """

    def __init__(
        self,
        capacity: int = DEFAULT_PENDING_CAPACITY,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:

        if (
            type(capacity) is not int
            or capacity <= 0
        ):
            raise ValueError(
                "Capacity must be a positive integer."
            )

        if not callable(clock):
            raise ValueError(
                "Clock must be callable."
            )

        self._capacity = capacity
        self._clock = clock

        self._pending: dict[
            str,
            PendingRequest,
        ] = {}

        self._sequence = 0

        self._lock = threading.Lock()

    # ==============================================
    # 4. PUBLIC PROPERTIES
    # ==============================================

    @property
    def capacity(self) -> int:

        return self._capacity

    @property
    def pending_count(self) -> int:

        with self._lock:

            return len(self._pending)

    def get(
        self,
        request_id: str,
    ) -> PendingRequest | None:

        with self._lock:

            return self._pending.get(request_id)

    def snapshot(
        self,
    ) -> tuple[PendingRequest, ...]:

        with self._lock:

            return tuple(
                self._pending.values()
            )

    # ==============================================
    # 5. REGISTER A REQUEST
    # ==============================================

    def register(
        self,
        command: ClientCommand,
        *,
        timeout: float,
    ) -> PendingRequest:
        """
        Reserve a request ID before submitting
        the corresponding frame to the send worker.

        Timeout starts at registration.
        """

        if not isinstance(
            command,
            ClientCommand,
        ):
            raise ValueError(
                "Invalid client command."
            )

        if not requires_request_id(command):
            raise ValueError(
                "Command does not require "
                "request tracking."
            )

        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError(
                "Timeout must be a finite "
                "positive number."
            )

        with self._lock:

            if len(self._pending) >= self._capacity:

                raise RequestTrackerFullError(
                    "Pending request capacity reached."
                )

            self._sequence += 1

            request_id = f"q{self._sequence}"

            if not is_identifier(request_id):
                raise OverflowError(
                    "Request ID limit reached."
                )

            now = self._clock()

            request = PendingRequest(
                request_id=request_id,
                command=command,
                created_at=now,
                deadline=now + timeout,
            )

            self._pending[request_id] = request

            return request

    # ==============================================
    # 6. RESPONSE ENVELOPE VALIDATION
    # ==============================================

    @staticmethod
    def _validate_response(
        message: DecodedMessage,
    ) -> tuple[str | None, str | None]:

        payload = message.payload

        if (
            "req_id" not in payload
            or "cmd" not in payload
        ):
            raise ResponseCorrelationError(
                "Missing response correlation fields."
            )

        request_id = payload["req_id"]
        command_name = payload["cmd"]

        if request_id is not None:

            if not is_identifier(request_id):

                raise ResponseCorrelationError(
                    "Invalid response request ID."
                )

        if command_name is not None:

            if (
                not isinstance(command_name, str)
                or not command_name
            ):

                raise ResponseCorrelationError(
                    "Invalid response command."
                )

        # ------------------------------------------
        # Validate OK envelope.
        # ------------------------------------------

        if message.command is ServerMessage.OK:

            if (
                request_id is None
                or command_name is None
            ):
                raise ResponseCorrelationError(
                    "OK requires req_id and cmd."
                )

            if not isinstance(
                payload.get("data"),
                dict,
            ):
                raise ResponseCorrelationError(
                    "OK data must be an object."
                )

            if message.error_code is not None:

                raise ResponseCorrelationError(
                    "OK cannot contain an error code."
                )

        # ------------------------------------------
        # Validate ERR envelope.
        # ------------------------------------------

        else:

            if (
                type(message.error_code) is not int
                or message.error_code <= 0
            ):
                raise ResponseCorrelationError(
                    "Invalid ERR numeric code."
                )

            error_message = payload.get(
                "message"
            )

            if (
                not isinstance(error_message, str)
                or not error_message
            ):
                raise ResponseCorrelationError(
                    "ERR requires an error message."
                )

        return request_id, command_name

    # ==============================================
    # 7. CORRELATE SERVER RESPONSE
    # ==============================================

    def resolve(
        self,
        message: DecodedMessage,
    ) -> RequestResult | None:
        """
        Resolve a pending request using OK or ERR.

        Return None for:
        - Unsolicited server events.
        - Unknown request IDs.
        - Duplicate or late responses.
        - ERR without a request ID.

        Raise ResponseCorrelationError for
        malformed or inconsistent responses.
        """

        if not isinstance(
            message,
            DecodedMessage,
        ):
            raise ValueError(
                "Expected DecodedMessage."
            )

        if not isinstance(
            message.command,
            ServerMessage,
        ):
            raise ResponseCorrelationError(
                "Expected a server message."
            )

        if message.command not in (
            ServerMessage.OK,
            ServerMessage.ERR,
        ):

            # Events do not complete requests.

            return None

        request_id, command_name = (
            self._validate_response(message)
        )

        if request_id is None:

            # ERR could not be associated with
            # a specific client request.

            return None

        with self._lock:

            request = self._pending.get(
                request_id
            )

            if request is None:

                return None

            # ERR may have a null cmd if the
            # server could not determine it.
            # A non-null cmd must match exactly.

            if (
                command_name is not None
                and command_name
                != request.command.value
            ):

                raise ResponseCorrelationError(
                    "Response command does not "
                    "match the pending request."
                )

            now = self._clock()

            del self._pending[request_id]

            if now >= request.deadline:

                return RequestResult(
                    request=request,
                    status=RequestStatus.TIMEOUT,
                    completed_at=now,
                )

            if message.command is ServerMessage.OK:

                status = RequestStatus.OK

            else:

                status = RequestStatus.ERR

            return RequestResult(
                request=request,
                status=status,
                completed_at=now,
                response=message,
            )

    # ==============================================
    # 8. EXPIRE TIMED-OUT REQUESTS
    # ==============================================

    def expire(
        self,
    ) -> tuple[RequestResult, ...]:
        """Remove requests whose deadlines passed."""

        with self._lock:

            now = self._clock()

            expired_ids = [
                request_id
                for request_id, request
                in self._pending.items()
                if now >= request.deadline
            ]

            results = []

            for request_id in expired_ids:

                request = self._pending.pop(
                    request_id
                )

                results.append(
                    RequestResult(
                        request=request,
                        status=RequestStatus.TIMEOUT,
                        completed_at=now,
                    )
                )

            return tuple(results)

    # ==============================================
    # 9. CANCEL ONE REQUEST
    # ==============================================

    def cancel(
        self,
        request_id: str,
    ) -> RequestResult | None:

        with self._lock:

            request = self._pending.pop(
                request_id,
                None,
            )

            if request is None:

                return None

            return RequestResult(
                request=request,
                status=RequestStatus.CANCELLED,
                completed_at=self._clock(),
            )

    # ==============================================
    # 10. CANCEL ALL REQUESTS
    # ==============================================

    def cancel_all(
        self,
    ) -> tuple[RequestResult, ...]:
        """
        Cancel every pending request.

        Used when a TCP connection is closed.
        """

        with self._lock:

            now = self._clock()

            results = tuple(
                RequestResult(
                    request=request,
                    status=RequestStatus.CANCELLED,
                    completed_at=now,
                )
                for request
                in self._pending.values()
            )

            self._pending.clear()

            return results
