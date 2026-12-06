"""Monotonic timer scheduler that admits TIMER control events to the coordinator."""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from common.validators import is_identifier
from server.application.event_admission import EventAdmission
from server.application.events import EventDraft, EventType, TimerPayload


LOGGER = logging.getLogger(__name__)
NANOSECONDS_PER_SECOND = 1_000_000_000
MAX_WAIT_SECONDS = 0.05


@dataclass(frozen=True, slots=True)
class _ScheduledTimer:
    timer_id: str
    timer_kind: str
    target_id: str
    generation: int
    deadline_ns: int


class Scheduler:
    """Thread-safe monotonic timer queue feeding EventAdmission.

    Callbacks never execute on the scheduler thread and business state is never
    mutated here: expired timers emit immutable TIMER events with generation
    numbers so the single-writer coordinator can discard stale triggers.
    """

    def __init__(
        self,
        admission: EventAdmission,
        *,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        if not isinstance(admission, EventAdmission):
            raise TypeError("Expected EventAdmission.")
        if not callable(clock_ns):
            raise TypeError("clock_ns must be callable.")
        self._admission = admission
        self._clock_ns = clock_ns
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._timers: dict[tuple[str, str], _ScheduledTimer] = {}
        self._accepting = True
        self._stop_requested = False
        self._thread: threading.Thread | None = None
        self.ready = threading.Event()

    def schedule(
        self,
        *,
        timer_kind: str,
        target_id: str,
        generation: int,
        delay_ns: int,
        base_ns: int | None = None,
    ) -> str:
        """Schedule or replace a timer for (timer_kind, target_id)."""
        if not is_identifier(timer_kind) or not is_identifier(target_id):
            raise ValueError("timer_kind and target_id must be valid identifiers.")
        if type(generation) is not int or generation < 0:
            raise ValueError("generation must be a non-negative integer.")
        if type(delay_ns) is not int or delay_ns < 0:
            raise ValueError("delay_ns must be a non-negative integer.")

        anchor_ns = self._clock_ns() if base_ns is None else base_ns
        if type(anchor_ns) is not int or anchor_ns < 0:
            raise ValueError("base_ns must be a non-negative integer.")
        timer = _ScheduledTimer(
            timer_id=uuid4().hex,
            timer_kind=timer_kind,
            target_id=target_id,
            generation=generation,
            deadline_ns=anchor_ns + delay_ns,
        )
        with self._condition:
            if not self._accepting:
                return timer.timer_id
            self._timers[(timer_kind, target_id)] = timer
            self._condition.notify_all()
        return timer.timer_id

    def cancel(self, *, timer_kind: str, target_id: str) -> bool:
        """Cancel a scheduled timer if it has not yet fired."""
        with self._condition:
            removed = self._timers.pop((timer_kind, target_id), None) is not None
            if removed:
                self._condition.notify_all()
            return removed

    def cancel_target(self, target_id: str) -> int:
        """Cancel all pending timers associated with target_id."""
        with self._condition:
            keys = [key for key in self._timers if key[1] == target_id]
            for key in keys:
                del self._timers[key]
            if keys:
                self._condition.notify_all()
            return len(keys)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._timers)

    def tick(self, now_ns: int | None = None) -> int:
        """Admit all timers whose deadlines have been reached; returns count admitted."""
        current_ns = self._clock_ns() if now_ns is None else now_ns
        due: list[_ScheduledTimer] = []
        with self._lock:
            if not self._accepting:
                return 0
            expired_keys = [
                key for key, timer in self._timers.items()
                if timer.deadline_ns <= current_ns
            ]
            for key in expired_keys:
                due.append(self._timers.pop(key))
        due.sort(key=lambda item: (item.deadline_ns, item.timer_id))

        admitted = 0
        for timer in due:
            draft = EventDraft(
                event_type=EventType.TIMER,
                connection_id=None,
                payload=TimerPayload(
                    timer_id=timer.timer_id,
                    timer_kind=timer.timer_kind,
                    target_id=timer.target_id,
                    generation=timer.generation,
                    deadline_ns=timer.deadline_ns,
                ),
            )
            result = self._admission.admit(draft)
            if result.accepted:
                admitted += 1
            else:
                LOGGER.warning(
                    "Timer admission rejected: kind=%s target=%s status=%s",
                    timer.timer_kind, timer.target_id, result.status.value,
                )
        return admitted

    def start(self) -> None:
        with self._condition:
            if self._thread is not None:
                raise RuntimeError("Scheduler already started.")
            self._stop_requested = False
            self._accepting = True
            self._thread = threading.Thread(
                target=self._run, name="application-scheduler", daemon=False,
            )
            self._thread.start()

    def stop_ingress(self) -> None:
        """Prevent new timer schedules/admissions while shutdown drains."""
        with self._condition:
            self._accepting = False
            self._timers.clear()
            self._condition.notify_all()

    def stop(self) -> None:
        with self._condition:
            self._accepting = False
            self._stop_requested = True
            self._timers.clear()
            self._condition.notify_all()

    def join(self, timeout: float | None = None) -> bool:
        thread = self._thread
        if thread is None or thread.ident is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def _run(self) -> None:
        self.ready.set()
        while True:
            with self._condition:
                if self._stop_requested:
                    return
            self.tick()
            with self._condition:
                if self._stop_requested:
                    return
                if not self._timers:
                    self._condition.wait(timeout=MAX_WAIT_SECONDS)
                    continue
                earliest = min(timer.deadline_ns for timer in self._timers.values())
                remaining_ns = max(0, earliest - self._clock_ns())
                if remaining_ns > 0:
                    self._condition.wait(
                        timeout=min(remaining_ns / NANOSECONDS_PER_SECOND, MAX_WAIT_SECONDS),
                    )
