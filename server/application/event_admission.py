"""LTM15 - VietType Race: N05.2 event admission and FIFO ordering.

Author: Nguyen
One bounded FIFO, shared ordinary capacity plus a control reserve.
Only admission assigns sequence and monotonic timestamps. Producers never
wait for a free queue slot; the single consumer may wait for data.
No network I/O, business callbacks, or database access under the lock.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from server.application.events import ApplicationEvent, EventDraft, TimerPayload

DEFAULT_NORMAL_CAPACITY: Final[int] = 1024
DEFAULT_CONTROL_RESERVE: Final[int] = 64


class AdmissionStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    NORMAL_FULL = "NORMAL_FULL"
    CONTROL_FULL = "CONTROL_FULL"
    NORMAL_STOPPED = "NORMAL_STOPPED"
    SEALED = "SEALED"
    NOT_DUE = "NOT_DUE"


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    status: AdmissionStatus
    event: ApplicationEvent | None = None

    @property
    def accepted(self) -> bool:
        return self.status is AdmissionStatus.ACCEPTED


@dataclass(frozen=True, slots=True)
class AdmissionSnapshot:
    pending_count: int
    normal_capacity: int
    control_reserve: int
    last_sequence: int
    last_received_at_ns: int | None
    accepting_normal: bool
    sealed: bool
    control_overflowed: bool

    @property
    def total_capacity(self) -> int:
        return self.normal_capacity + self.control_reserve


class EventAdmission:
    """Multiple producers, one FIFO consumer.

    The ordinary threshold applies to total queued events, including
    control events. Controls can use the entire capacity. No event can
    overtake an earlier accepted event. A rejection consumes no sequence.

    An exhausted control reserve latches a fatal-overload indication and
    stops ordinary admission. The caller/lifecycle must react to CONTROL_FULL
    out of band (safe shutdown or bounded retry after space becomes available).
    This class does not guarantee delivery of rejected control events.

    Clock injection is for deterministic tests; the clock must be a trusted,
    fast, nonblocking monotonic-nanosecond source, never a producer callback.
    """

    def __init__(self, normal_capacity: int = DEFAULT_NORMAL_CAPACITY,
                 control_reserve: int = DEFAULT_CONTROL_RESERVE, *,
                 clock_ns: Callable[[], int] = time.monotonic_ns) -> None:
        if type(normal_capacity) is not int or normal_capacity < 1:
            raise ValueError("normal_capacity must be a positive integer.")
        if type(control_reserve) is not int or control_reserve < 1:
            raise ValueError("control_reserve must be a positive integer.")
        if not callable(clock_ns):
            raise ValueError("clock_ns must be callable.")
        self._normal_capacity = normal_capacity
        self._control_reserve = control_reserve
        self._total_capacity = normal_capacity + control_reserve
        self._clock_ns = clock_ns
        self._queue: deque[ApplicationEvent] = deque()
        self._condition = threading.Condition(threading.Lock())
        self._last_sequence = 0
        self._last_received_at_ns: int | None = None
        self._accepting_normal = True
        self._sealed = False
        self._control_overflowed = False

    @property
    def normal_capacity(self) -> int:
        return self._normal_capacity

    @property
    def control_reserve(self) -> int:
        return self._control_reserve

    @property
    def total_capacity(self) -> int:
        return self._total_capacity

    @property
    def pending_count(self) -> int:
        with self._condition:
            return len(self._queue)

    def snapshot(self) -> AdmissionSnapshot:
        """Capture a consistent, immutable metadata snapshot."""
        with self._condition:
            return AdmissionSnapshot(
                pending_count=len(self._queue),
                normal_capacity=self._normal_capacity,
                control_reserve=self._control_reserve,
                last_sequence=self._last_sequence,
                last_received_at_ns=self._last_received_at_ns,
                accepting_normal=self._accepting_normal,
                sealed=self._sealed,
                control_overflowed=self._control_overflowed,
            )

    def _read_clock_ns(self) -> int:
        """Only called while holding the admission lock."""
        now = self._clock_ns()
        if type(now) is not int or now < 0:
            raise ValueError("clock_ns must return a nonnegative integer.")
        if self._last_received_at_ns is not None and now < self._last_received_at_ns:
            raise RuntimeError("Admission clock moved backwards.")
        return now

    def admit(self, draft: EventDraft) -> AdmissionResult:
        """Attempt admission without waiting for queue capacity.

        A short mutex acquisition is still required; this is not lock-free.
        Sequence, timestamp and append share the same critical section.
        Draft creation/validation should already have occurred outside it.
        """
        if type(draft) is not EventDraft:
            raise ValueError("Expected an unstamped EventDraft.")
        with self._condition:
            if self._sealed:
                return AdmissionResult(AdmissionStatus.SEALED)

            is_control = draft.is_control
            if not is_control:
                if not self._accepting_normal:
                    return AdmissionResult(AdmissionStatus.NORMAL_STOPPED)
                if len(self._queue) >= self._normal_capacity:
                    return AdmissionResult(AdmissionStatus.NORMAL_FULL)

            # An early timer is not an overload and must not use reserve.
            now = self._read_clock_ns()
            if isinstance(draft.payload, TimerPayload) and now < draft.payload.deadline_ns:
                return AdmissionResult(AdmissionStatus.NOT_DUE)

            if len(self._queue) >= self._total_capacity:
                # Only control events can reach this branch.
                self._control_overflowed = True
                self._accepting_normal = False
                return AdmissionResult(AdmissionStatus.CONTROL_FULL)

            event = ApplicationEvent.from_draft(
                draft,
                sequence=self._last_sequence + 1,
                received_at_ns=now,
            )
            self._queue.append(event)
            self._last_sequence = event.sequence
            self._last_received_at_ns = event.received_at_ns
            self._condition.notify()
            return AdmissionResult(AdmissionStatus.ACCEPTED, event)

    def take(self, timeout: float | None = None) -> ApplicationEvent | None:
        """Take the oldest event, waiting only if needed.

        None means no event before timeout, or sealed and drained.
        The application must enforce exactly one coordinator consumer.
        Timeout uses the real condition clock, not the injected event clock.
        """
        if timeout is not None and (
            type(timeout) not in (int, float)
            or not 0 <= timeout <= threading.TIMEOUT_MAX
            or not math.isfinite(timeout)
        ):
            raise ValueError("timeout must be None or a finite nonnegative duration.")
        with self._condition:
            self._condition.wait_for(
                lambda: bool(self._queue) or self._sealed,
                timeout=timeout,
            )
            if self._queue:
                return self._queue.popleft()
            return None

    def take_nowait(self) -> ApplicationEvent | None:
        return self.take(timeout=0)

    def stop_normal(self) -> bool:
        """Stop ordinary admissions; still accept controls and drain FIFO."""
        with self._condition:
            if not self._accepting_normal:
                return False
            self._accepting_normal = False
            return True

    def seal(self) -> bool:
        """Reject all future admissions and wake consumers.

        Accepted events remain available. Lifecycle must stop producers and
        complete essential cleanup before sealing; this is not automatic
        business shutdown and does not discard pending events.
        """
        with self._condition:
            if self._sealed:
                return False
            self._accepting_normal = False
            self._sealed = True
            self._condition.notify_all()
            return True
