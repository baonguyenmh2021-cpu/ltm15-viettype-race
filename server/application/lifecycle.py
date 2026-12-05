"""LTM15 - VietType Race: N05.8 application lifecycle foundation.
Author: Nguyen

One supervisory owner thread. Network/scheduler/persistence integrations are
explicit adapters, not implemented here. Never join workers on Coordinator.
Accepted events are not replayed or discarded to manufacture clean shutdown.
"""
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from common.validators import is_identifier
from server.application.coordinator import ApplicationCoordinator, CoordinatorState
from server.application.event_admission import EventAdmission
from server.application.events import EventDraft, EventType, ShutdownPayload
from server.application.worker_pool import BackgroundWorkerPool, PoolState

LOGGER = logging.getLogger(__name__)
DEFAULT_SHUTDOWN_TIMEOUT: Final = 10.0
DEFAULT_DISCONNECT_CAPACITY: Final = 50
POLL_INTERVAL: Final = 0.02


class LifecycleState(StrEnum):
    NEW = "NEW"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class LifecycleIssue:
    stage: str
    code: str


@dataclass(frozen=True, slots=True)
class ShutdownReport:
    state: LifecycleState
    issues: tuple[LifecycleIssue, ...]
    shutdown_sequence: int | None
    pending_events: int
    outstanding_jobs: int
    undelivered_completions: int
    pending_disconnects: int
    coordinator_alive: bool
    workers_alive: bool
    producers_quiesced: bool

    @property
    def clean(self) -> bool:
        return self.state is LifecycleState.STOPPED


class ApplicationLifecycle:
    """Supervise one application lifetime from the constructing thread.

    Configured components must share the same admission queue. A runtime
    without background operations can omit the pool by passing None.
    Adapters are mandatory: start_producers() starts external producers;
    stop_ingress() stops NEW external work, not completion/cleanup delivery;
    quiesce_producers(remaining_seconds) stops and joins all external producers
    and reports True ONLY after their final events have been admitted;
    disconnect(connection_id, reason) accepts/initiates physical close without
    waiting for Coordinator. Missing/already closed connections are no-ops.

    All adapters run on the supervisor, must be bounded, and must not depend
    on a subsequent supervisor poll to return. Quiesce must arrange its own
    dependency ordering (e.g. persistence writer vs cleanup callbacks).
    SHUTDOWN handler must enter business shutdown mode; trailing handlers must
    not spawn work on a component already stopped or request new physical
    disconnects after external producers have quiesced. The pool is drained before
    final producer quiescence; a watermark is processed before quiescence.

    Only request_shutdown and request_disconnect are cross-thread mutators.
    poll() is called regularly by the supervisor, or use run_until_shutdown().
    Timeout is cooperative: Python cannot forcibly interrupt a blocked adapter
    or handler. FAILED is terminal, not evidence that all threads are gone.
    """

    def __init__(self, admission: EventAdmission, coordinator: ApplicationCoordinator,
                 pool: BackgroundWorkerPool | None, *,
                 start_producers: Callable[[], None], stop_ingress: Callable[[], None],
                 quiesce_producers: Callable[[float], bool],
                 disconnect: Callable[[str, str], None],
                 disconnect_capacity: int = DEFAULT_DISCONNECT_CAPACITY) -> None:
        if (not isinstance(admission, EventAdmission)
                or not isinstance(coordinator, ApplicationCoordinator)
                or (pool is not None and not isinstance(pool, BackgroundWorkerPool))):
            raise TypeError("Expected application components.")
        if not all(callable(fn) for fn in (start_producers, stop_ingress, quiesce_producers, disconnect)):
            raise ValueError("External lifecycle adapters are required.")
        if type(disconnect_capacity) is not int or disconnect_capacity < 1:
            raise ValueError("disconnect_capacity must be a positive integer.")
        if (coordinator.state is not CoordinatorState.NEW
                or (pool is not None and pool.state is not PoolState.NEW)):
            raise ValueError("Lifecycle requires fresh components.")
        self._admission = admission
        self._coordinator = coordinator
        self._pool = pool
        self._start_producers = start_producers
        self._stop_ingress = stop_ingress
        self._quiesce_producers = quiesce_producers
        self._disconnect = disconnect
        self._capacity = disconnect_capacity
        self._owner = threading.current_thread()
        self._lock = threading.Lock()
        self._state = LifecycleState.NEW
        self._stop_requested = threading.Event()
        self._mailbox: dict[str, str] = {}
        self._failed_disconnects: set[str] = set()
        self._mailbox_open = True
        self._issues: list[LifecycleIssue] = []
        self._external_attempted = False
        self._external_quiesced = True
        self._shutdown_sequence: int | None = None
        self._report: ShutdownReport | None = None

    @property
    def state(self) -> LifecycleState:
        with self._lock:
            return self._state

    @property
    def shutdown_requested(self) -> bool:
        return self._stop_requested.is_set()

    @property
    def pending_disconnects(self) -> int:
        with self._lock:
            return len(self._mailbox)

    @property
    def report(self) -> ShutdownReport | None:
        self._assert_owner()
        return self._report

    def _assert_owner(self) -> None:
        if threading.current_thread() is not self._owner:
            raise RuntimeError("Lifecycle requires its supervisor thread.")

    def _set_state(self, state: LifecycleState) -> None:
        with self._lock:
            self._state = state

    def _issue(self, stage: str, code: str) -> None:
        # Only fixed stage names and safe exception type/status metadata.
        issue = LifecycleIssue(stage, code)
        if issue not in self._issues:
            self._issues.append(issue)
            LOGGER.error("Lifecycle issue: stage=%s code=%s", stage, code)
        self._stop_requested.set()
        self._admission.stop_normal()

    @staticmethod
    def _timeout(value: float) -> float:
        if (type(value) not in (float, int) or not 0 <= value <= threading.TIMEOUT_MAX
                or not math.isfinite(value)):
            raise ValueError("Invalid shutdown timeout.")
        return float(value)

    @staticmethod
    def _remaining(deadline: float) -> float:
        return max(0.0, deadline - time.monotonic())

    def request_shutdown(self) -> None:
        """Thread-safe stop signal; actual shutdown occurs on supervisor."""
        self._stop_requested.set()

    def request_disconnect(self, connection_id: str, reason: str) -> None:
        """Publisher adapter: bounded, deduplicated, no socket I/O or wait.

        A full mailbox raises; Coordinator fail-fast/supervisor detects it.
        A request already pending retains its first reason. The adapter that
        performs closure must itself be idempotent across repeated requests.
        """
        if not is_identifier(connection_id) or type(reason) is not str or not reason.strip() or len(reason) > 256:
            raise ValueError("Invalid disconnect request.")
        with self._lock:
            if not self._mailbox_open or self._state not in (LifecycleState.STARTING, LifecycleState.RUNNING, LifecycleState.STOPPING):
                raise RuntimeError("Disconnect mailbox is not accepting requests.")
            if connection_id in self._mailbox:
                return
            if len(self._mailbox) >= self._capacity:
                raise BufferError("Disconnect mailbox is full.")
            self._mailbox[connection_id] = reason

    def _pump_disconnects(self) -> None:
        # Take a bounded snapshot. Keep failed requests for diagnostics; do
        # not automatically repeat a callback with possible partial effects.
        with self._lock:
            batch = tuple(self._mailbox.items())
        for connection_id, reason in batch:
            if connection_id in self._failed_disconnects:
                continue
            if self._external_attempted and self._external_quiesced:
                self._issue("DISCONNECT", "AFTER_PRODUCER_QUIESCENCE")
            try:
                if self._disconnect(connection_id, reason) is not None:
                    raise RuntimeError("Disconnect adapter must return None.")
            except Exception as error:
                self._failed_disconnects.add(connection_id)
                self._issue("DISCONNECT", type(error).__name__)
            else:
                with self._lock:
                    self._mailbox.pop(connection_id, None)

    def _check_health(self, *, running: bool) -> None:
        if self._admission.snapshot().control_overflowed:
            self._issue("ADMISSION", "CONTROL_FULL")
        if self._coordinator.state is CoordinatorState.FAILED:
            self._issue("COORDINATOR", "FAILED")
        if self._pool is not None and self._pool.state is PoolState.FAILED:
            self._issue("WORKER_POOL", "FAILED")
        if running:
            if self._coordinator.state is not CoordinatorState.RUNNING or not self._coordinator.is_alive:
                self._issue("COORDINATOR", "UNEXPECTED_STOP")
            if self._pool is not None and (self._pool.state is not PoolState.RUNNING or not self._pool.is_alive):
                self._issue("WORKER_POOL", "UNEXPECTED_STOP")
            if self._admission.snapshot().sealed:
                self._issue("ADMISSION", "UNEXPECTED_SEAL")

    def _call_none(self, stage: str, callback: Callable[[], None]) -> bool:
        try:
            if callback() is not None:
                raise RuntimeError("Lifecycle callback must return None.")
            return True
        except Exception as error:
            self._issue(stage, type(error).__name__)
            return False

    def start(self, *, cleanup_timeout: float = DEFAULT_SHUTDOWN_TIMEOUT) -> bool:
        """Start core before external intake; roll back partial startup."""
        self._assert_owner()
        self._timeout(cleanup_timeout)
        if self.state is not LifecycleState.NEW:
            raise RuntimeError("Lifecycle cannot be restarted.")
        self._set_state(LifecycleState.STARTING)
        try:
            if self._pool is not None:
                self._pool.start()
            self._coordinator.start()
            self._external_attempted = True
            self._external_quiesced = False
            if self._start_producers() is not None:
                raise RuntimeError("Start adapter must return None.")
            self._set_state(LifecycleState.RUNNING)
            self._check_health(running=True)
            if not self._issues:
                return True
        except (Exception, KeyboardInterrupt) as error:
            self._issue("STARTUP", type(error).__name__)
        self.shutdown(cleanup_timeout)
        return False

    def poll(self) -> bool:
        """Pump disconnects and health; False means supervisor must shutdown."""
        self._assert_owner()
        if self.state is not LifecycleState.RUNNING:
            raise RuntimeError("poll requires RUNNING lifecycle.")
        self._pump_disconnects()
        self._check_health(running=True)
        return not self.shutdown_requested

    def run_until_shutdown(self, *, timeout: float = DEFAULT_SHUTDOWN_TIMEOUT) -> ShutdownReport:
        """Supervisory loop, e.g. from main; Ctrl+C requests normal shutdown."""
        self._assert_owner()
        self._timeout(timeout)
        try:
            while self.poll():
                self._stop_requested.wait(POLL_INTERVAL)
        except KeyboardInterrupt:
            self.request_shutdown()
        return self.shutdown(timeout)

    def _wait_sequence(self, sequence: int, deadline: float, stage: str) -> bool:
        while True:
            self._pump_disconnects()
            self._check_health(running=False)
            snap = self._coordinator.snapshot()
            if snap.last_processed_sequence >= sequence:
                return True
            if snap.state is not CoordinatorState.RUNNING:
                self._issue(stage, "COORDINATOR_NOT_RUNNING")
                return False
            remaining = self._remaining(deadline)
            if remaining <= 0:
                self._issue(stage, "TIMEOUT")
                return False
            time.sleep(min(POLL_INTERVAL, remaining))

    def _join_pool(self, deadline: float) -> bool:
        if self._pool is None:
            return True
        while True:
            self._pump_disconnects()
            try:
                joined = self._pool.join(min(POLL_INTERVAL, self._remaining(deadline)))
            except Exception as error:
                self._issue("JOIN_POOL", type(error).__name__)
                return False
            self._check_health(running=False)
            if joined:
                return True
            if self._remaining(deadline) <= 0:
                self._issue("JOIN_POOL", "TIMEOUT")
                return False

    def _join_coordinator(self, deadline: float) -> None:
        if self._coordinator.state is CoordinatorState.NEW:
            return
        while True:
            self._pump_disconnects()
            try:
                joined = self._coordinator.join(min(POLL_INTERVAL, self._remaining(deadline)))
            except Exception as error:
                self._issue("JOIN_COORDINATOR", type(error).__name__)
                return
            if joined:
                return
            if self._remaining(deadline) <= 0:
                self._issue("JOIN_COORDINATOR", "TIMEOUT")
                return

    def shutdown(self, timeout: float = DEFAULT_SHUTDOWN_TIMEOUT) -> ShutdownReport:
        """Stop intake, FIFO shutdown barrier, drain jobs, quiesce, seal, join.

        All waits share one monotonic deadline. On failure, cleanup is best
        effort, never a guarantee of termination. No automatic event replay.
        """
        self._assert_owner()
        timeout = self._timeout(timeout)
        if self._report is not None:
            return self._report
        if self.state is LifecycleState.STOPPING:
            raise RuntimeError("Reentrant shutdown.")
        deadline = time.monotonic() + timeout
        was_running = self.state is LifecycleState.RUNNING
        if was_running:
            # Detect an externally stopped component even when shutdown is
            # called directly, without a preceding supervisor poll.
            self._check_health(running=True)
        self._set_state(LifecycleState.STOPPING)
        self.request_shutdown()
        self._admission.stop_normal()
        if self._external_attempted:
            self._call_none("STOP_INGRESS", self._stop_ingress)
        self._check_health(running=False)
        self._pump_disconnects()

        if self._coordinator.state is CoordinatorState.RUNNING:
            try:
                result = self._admission.admit(EventDraft(event_type=EventType.SHUTDOWN,
                    connection_id=None, payload=ShutdownPayload()))
                if result.accepted:
                    self._shutdown_sequence = result.event.sequence
                    self._wait_sequence(self._shutdown_sequence, deadline, "SHUTDOWN_BARRIER")
                else:
                    self._issue("SHUTDOWN_ADMISSION", result.status.value)
            except Exception as error:
                self._issue("SHUTDOWN_ADMISSION", type(error).__name__)

        # Keep the consumer and admission alive until job handoff finishes.
        try:
            if self._pool is not None:
                self._pool.stop_accepting()
        except Exception as error:
            self._issue("STOP_POOL", type(error).__name__)
        pool_joined = self._join_pool(deadline)
        if pool_joined and self._coordinator.state is CoordinatorState.RUNNING:
            # All admitted completions up to this watermark are handled before
            # the external persistence/scheduler/network producers are stopped.
            watermark = self._admission.snapshot().last_sequence
            self._wait_sequence(watermark, deadline, "COMPLETION_BARRIER")

        if self._external_attempted:
            try:
                result = self._quiesce_producers(self._remaining(deadline))
                self._external_quiesced = result is True
                if not self._external_quiesced:
                    self._issue("QUIESCE_PRODUCERS", "INCOMPLETE")
            except Exception as error:
                self._issue("QUIESCE_PRODUCERS", type(error).__name__)
        # Process the final cleanup events while admission is still open.
        # A producer that claims quiescence must not require a new physical
        # close request after this point. Such a request is still attempted
        # for best-effort cleanup, but the report cannot certify quiescence.
        if self._external_attempted and self._external_quiesced:
            if self._coordinator.state is CoordinatorState.RUNNING:
                self._wait_sequence(self._admission.snapshot().last_sequence,
                                    deadline, "FINAL_CLEANUP_BARRIER")
            self._pump_disconnects()
        # Even on failure wake a healthy idle consumer; if producers remain
        # alive the report is FAILED and rejected future events are possible.
        self._admission.seal()
        self._join_coordinator(deadline)
        with self._lock:
            self._mailbox_open = False
        self._pump_disconnects()
        self._check_health(running=False)
        a = self._admission.snapshot()
        p = self._pool.snapshot() if self._pool is not None else None
        pool_alive = self._pool is not None and self._pool.is_alive
        c = self._coordinator.snapshot()
        if a.pending_count or c.last_processed_sequence != a.last_sequence:
            self._issue("DRAIN", "UNPROCESSED_EVENTS")
        if p is not None and (p.outstanding_count or p.undelivered_count or p.accepted_count != p.admitted_count):
            self._issue("DRAIN", "INCOMPLETE_JOBS")
        if self.pending_disconnects:
            self._issue("DRAIN", "PENDING_DISCONNECTS")
        if self._coordinator.is_alive or pool_alive:
            self._issue("DRAIN", "LIVE_THREADS")
        if (c.state not in (CoordinatorState.NEW, CoordinatorState.STOPPED)
                or (p is not None and p.state is not PoolState.STOPPED)):
            self._issue("DRAIN", "INVALID_TERMINAL_STATE")
        if time.monotonic() > deadline:
            self._issue("SHUTDOWN", "DEADLINE_EXCEEDED")
        state = LifecycleState.FAILED if self._issues else LifecycleState.STOPPED
        self._set_state(state)
        self._report = ShutdownReport(state, tuple(self._issues), self._shutdown_sequence,
            a.pending_count, p.outstanding_count if p is not None else 0,
            p.undelivered_count if p is not None else 0, self.pending_disconnects,
            self._coordinator.is_alive, pool_alive, self._external_quiesced)
        return self._report
