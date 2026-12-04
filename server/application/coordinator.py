"""LTM15 - VietType Race: N05.3 single-writer application coordinator.

Author: Nguyen
One consumer for an EventAdmission instance. Handlers run serially on the
coordinator thread, never while its metadata lock or the admission lock is
held. Handlers must not block on network, disk, database, or worker results.

Lifecycle (N05.8) owns producer quiescence, cleanup, and final admission
sealing. A SHUTDOWN event stops ordinary admission but does not seal the
queue. Expected business rejections must be handled inside the dispatcher;
an unexpected escaping exception is fatal, not a request-level ERR.
"""

import logging
import math
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from weakref import WeakSet

from server.application.event_admission import EventAdmission
from server.application.events import ApplicationEvent, EventType

LOGGER = logging.getLogger(__name__)

EventHandler = Callable[[ApplicationEvent], None]


class CoordinatorState(StrEnum):
    NEW = "NEW"
    RUNNING = "RUNNING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class FailureStage(StrEnum):
    STARTUP = "STARTUP"
    TAKE = "TAKE"
    ORDERING = "ORDERING"
    HANDLER = "HANDLER"


class CoordinatorOrderingError(RuntimeError):
    """A gap, duplicate, or timestamp regression was detected."""


@dataclass(frozen=True, slots=True)
class CoordinatorFailure:
    """Safe failure metadata, not a live exception or raw command payload."""

    stage: FailureStage
    exception_type: str
    sequence: int | None = None
    event_type: EventType | None = None


@dataclass(frozen=True, slots=True)
class CoordinatorSnapshot:
    state: CoordinatorState
    processed_count: int
    last_processed_sequence: int
    last_received_at_ns: int | None
    in_flight_sequence: int | None
    shutdown_seen: bool
    failure: CoordinatorFailure | None


class ApplicationCoordinator:
    """Own one serial event-processing thread for one server lifetime.

    Supply exactly one callable for every EventType. The caller must not
    consume from admission directly while this coordinator owns it. A weak
    ownership registry also prevents two coordinators starting on the same
    admission instance. Neither a coordinator nor its admission is reusable
    after termination. This is a thread-ownership contract, not a security
    sandbox for arbitrary Python handlers.

    STOPPED means all accepted events were handled and the queue was sealed
    and drained. It does not certify successful DB persistence, no rejected
    controls, or a complete server shutdown; Lifecycle checks those separately.
    """

    _claims: WeakSet[EventAdmission] = WeakSet()
    _claims_lock = threading.Lock()

    def __init__(self, admission: EventAdmission,
                 handlers: Mapping[EventType, EventHandler]) -> None:
        if not isinstance(admission, EventAdmission):
            raise TypeError("Expected EventAdmission.")
        if not isinstance(handlers, Mapping):
            raise TypeError("handlers must be a mapping.")
        copied = dict(handlers)
        if (any(type(key) is not EventType for key in copied)
                or set(copied) != set(EventType)):
            raise ValueError("Exactly one handler for every EventType is required.")
        if not all(callable(handler) for handler in copied.values()):
            raise ValueError("Every handler must be callable.")

        self._admission = admission
        self._handlers = MappingProxyType(copied)
        self._lock = threading.Lock()
        self._state = CoordinatorState.NEW
        self._processed_count = 0
        self._last_processed_sequence = 0
        self._last_received_at_ns: int | None = None
        self._in_flight_sequence: int | None = None
        self._shutdown_seen = False
        self._failure: CoordinatorFailure | None = None
        self._thread = threading.Thread(
            target=self._run, name="application-coordinator", daemon=False,
        )

    @property
    def state(self) -> CoordinatorState:
        with self._lock:
            return self._state

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def snapshot(self) -> CoordinatorSnapshot:
        """Capture coordinator metadata; no business state is exposed."""
        with self._lock:
            return CoordinatorSnapshot(
                state=self._state,
                processed_count=self._processed_count,
                last_processed_sequence=self._last_processed_sequence,
                last_received_at_ns=self._last_received_at_ns,
                in_flight_sequence=self._in_flight_sequence,
                shutdown_seen=self._shutdown_seen,
                failure=self._failure,
            )

    def assert_owner_thread(self) -> None:
        """Optional guard for business registries and handler adapters."""
        if threading.current_thread() is not self._thread:
            raise RuntimeError("Business state requires the coordinator thread.")

    def start(self) -> None:
        """Start once; a competing coordinator cannot claim this admission."""
        with self._lock:
            if self._state is not CoordinatorState.NEW:
                raise RuntimeError("Coordinator cannot be restarted.")
            with ApplicationCoordinator._claims_lock:
                if self._admission in ApplicationCoordinator._claims:
                    raise RuntimeError("Admission already has a coordinator owner.")
                ApplicationCoordinator._claims.add(self._admission)
            self._state = CoordinatorState.RUNNING
            try:
                self._thread.start()
            except Exception as error:
                self._failure = CoordinatorFailure(
                    FailureStage.STARTUP, type(error).__name__,
                )
                self._admission.seal()
                self._state = CoordinatorState.FAILED
                raise

    def join(self, timeout: float | None = None) -> bool:
        """Wait for termination, returning False on timeout.

        Does not request shutdown and must not be called from a handler.
        The caller should use a bounded timeout during server shutdown.
        """
        if timeout is not None and (
            type(timeout) not in (int, float)
            or not 0 <= timeout <= threading.TIMEOUT_MAX
            or not math.isfinite(timeout)
        ):
            raise ValueError("Invalid join timeout.")
        if threading.current_thread() is self._thread:
            raise RuntimeError("Coordinator cannot join itself.")
        with self._lock:
            if self._state is CoordinatorState.NEW:
                raise RuntimeError("Coordinator has not been started.")
            started = self._thread.ident is not None
        if started:
            self._thread.join(timeout=timeout)
        return not self._thread.is_alive()

    def _check_order(self, event: ApplicationEvent) -> None:
        if type(event) is not ApplicationEvent:
            raise CoordinatorOrderingError("Expected an admitted ApplicationEvent.")
        with self._lock:
            if event.sequence != self._last_processed_sequence + 1:
                raise CoordinatorOrderingError("Event sequence is not contiguous.")
            if (self._last_received_at_ns is not None
                    and event.received_at_ns < self._last_received_at_ns):
                raise CoordinatorOrderingError("Event timestamp moved backwards.")
            self._in_flight_sequence = event.sequence

    def _record_success(self, event: ApplicationEvent) -> None:
        with self._lock:
            self._processed_count += 1
            self._last_processed_sequence = event.sequence
            self._last_received_at_ns = event.received_at_ns
            self._in_flight_sequence = None
            if event.event_type is EventType.SHUTDOWN:
                self._shutdown_seen = True

    def _record_failure(self, stage: FailureStage, error: BaseException,
                        event: ApplicationEvent | None) -> None:
        # Stop accepting every event: there is no safe consumer anymore.
        # Keep the remaining FIFO intact for diagnosis/lifecycle; never replay
        # automatically because the failing handler may have partial effects.
        self._admission.seal()
        failure = CoordinatorFailure(
            stage=stage,
            exception_type=type(error).__name__,
            sequence=event.sequence if type(event) is ApplicationEvent else None,
            event_type=event.event_type if type(event) is ApplicationEvent else None,
        )
        with self._lock:
            self._failure = failure
            self._in_flight_sequence = None
            self._state = CoordinatorState.FAILED
        # No exception message, traceback, credentials, or raw payload.
        LOGGER.error("Coordinator failed: stage=%s exception=%s sequence=%s type=%s",
                     failure.stage.value, failure.exception_type,
                     failure.sequence, failure.event_type)

    def _run(self) -> None:
        self.assert_owner_thread()
        event: ApplicationEvent | None = None
        stage = FailureStage.TAKE
        try:
            while True:
                event = None
                stage = FailureStage.TAKE
                # An indefinite wait is safe: seal() wakes the consumer.
                # This is the only intentionally blocking operation in the loop.
                event = self._admission.take()
                stage = FailureStage.ORDERING
                if event is None:
                    snapshot = self._admission.snapshot()
                    # Detect an accidental external consumer, even if it stole
                    # the last event and there is no subsequent sequence gap.
                    if (not snapshot.sealed or snapshot.pending_count != 0
                            or snapshot.last_sequence != self._last_processed_sequence):
                        raise CoordinatorOrderingError("Admission was not fully drained by its owner.")
                    with self._lock:
                        self._state = CoordinatorState.STOPPED
                    return

                self._check_order(event)
                stage = FailureStage.HANDLER
                if event.event_type is EventType.SHUTDOWN:
                    # Lifecycle should stop ordinary producers before admitting
                    # SHUTDOWN. This is a defensive fallback, not a priority jump.
                    self._admission.stop_normal()
                self._handlers[event.event_type](event)
                self._record_success(event)
        except BaseException as error:
            # Thread boundary: even SystemExit must not silently orphan the FIFO.
            self._record_failure(stage, error, event)
