"""LTM15 - VietType Race: N05.7 bounded background worker pool.

Author: Nguyen
Only the coordinator submits jobs. Workers perform detached computations or
I/O. A dedicated single-worker pool may own transactional persistence jobs.
Workers must not mutate registries or send TCP messages. All completions
re-enter the common admission FIFO. A successful
submission is not a successful operation, nor a delivered completion.
Lifecycle must keep admission open until the pool has drained and joined.
"""

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from common.error_codes import DraftErrorCode
from common.validators import is_identifier
from server.application.event_admission import AdmissionStatus, EventAdmission
from server.application.events import CompletionPayload, EventDraft, EventType

LOGGER = logging.getLogger(__name__)
DEFAULT_WORKERS: Final = 2
DEFAULT_MAX_OUTSTANDING: Final = 64
DEFAULT_PER_CONNECTION_LIMIT: Final = 2
MAX_JOB_DEPTH: Final = 32


def _freeze(value: object, depth: int = 0) -> object:
    if depth > MAX_JOB_DEPTH:
        raise ValueError("Job input nesting is too deep.")
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("Non-finite job input.")
        return value
    if type(value) is str:
        if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("Invalid job input Unicode.")
        return value
    if type(value) in (dict, MappingProxyType):
        copied = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Job input keys must be strings.")
            _freeze(key, depth + 1)
            copied[key] = _freeze(item, depth + 1)
        return MappingProxyType(copied)
    if type(value) in (list, tuple):
        return tuple(_freeze(item, depth + 1) for item in value)
    raise ValueError("Job input must be JSON-compatible.")


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


class PoolState(StrEnum):
    NEW = "NEW"
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class JobSubmitStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    NOT_RUNNING = "NOT_RUNNING"
    UNKNOWN_OPERATION = "UNKNOWN_OPERATION"
    FULL = "FULL"
    CONNECTION_FULL = "CONNECTION_FULL"


class WorkerJobRejected(Exception):
    """Expected background-operation failure with a safe internal code."""

    def __init__(self, code: DraftErrorCode) -> None:
        if type(code) is not DraftErrorCode:
            raise ValueError("Expected DraftErrorCode.")
        self.code = code
        super().__init__(code.name)


@dataclass(frozen=True, slots=True, kw_only=True)
class JobDraft:
    operation: str
    connection_id: str | None = None
    session_generation: int | None = None
    data: Mapping[str, object] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not is_identifier(self.operation):
            raise ValueError("Invalid operation.")
        if self.connection_id is None:
            if self.session_generation is not None:
                raise ValueError("Global job cannot carry a session generation.")
        else:
            if not is_identifier(self.connection_id):
                raise ValueError("Invalid connection ID.")
            # Use generation 0 (or the registry's current epoch) before login.
            if type(self.session_generation) is not int or self.session_generation < 0:
                raise ValueError("Connection job requires a nonnegative generation.")
        if type(self.data) not in (dict, MappingProxyType):
            raise ValueError("Job data must be a JSON object.")
        object.__setattr__(self, "data", _freeze(self.data))

    def copy_data(self) -> dict[str, object]:
        return _thaw(self.data)


@dataclass(frozen=True, slots=True)
class WorkerJob:
    job_id: str
    draft: JobDraft

    @property
    def operation(self) -> str:
        return self.draft.operation

    def copy_data(self) -> dict[str, object]:
        return self.draft.copy_data()


@dataclass(frozen=True, slots=True)
class JobSubmission:
    status: JobSubmitStatus
    job_id: str | None = None

    @property
    def accepted(self) -> bool:
        return self.status is JobSubmitStatus.ACCEPTED


@dataclass(frozen=True, slots=True)
class UndeliveredCompletion:
    """Bounded diagnostic/reconciliation record; never auto-replayed."""
    draft: EventDraft = field(repr=False)
    status: AdmissionStatus | None = None
    exception_type: str | None = None


@dataclass(frozen=True, slots=True)
class WorkerPoolSnapshot:
    state: PoolState
    queued_count: int
    active_count: int
    outstanding_count: int
    accepted_count: int
    completed_count: int
    admitted_count: int
    failed_job_count: int
    undelivered_count: int
    live_workers: int
    failure_type: str | None


JobHandler = Callable[[WorkerJob], dict[str, object]]


class BackgroundWorkerPool:
    """One lifecycle, bounded outstanding work, static handler registry.

    Capacity includes queued, running and completion-admission work. The
    connection limit applies until a completion admission attempt finishes,
    NOT until the coordinator applies the result. A later job registry must
    enforce pending business requests until the completion is consumed.

    If completion admission fails, stop accepting new jobs permanently, keep
    the failed completion for lifecycle reconciliation, and drain accepted jobs.
    No silent loss or automatic retry. FAILED may still have live workers.
    Handlers must use bounded I/O and close their own resources; Python threads
    cannot be forcibly cancelled. This is not a security sandbox for handlers.
    """

    def __init__(self, admission: EventAdmission,
                 handlers: Mapping[str, JobHandler], *,
                 assert_owner: Callable[[], None],
                 worker_count: int = DEFAULT_WORKERS,
                 max_outstanding: int = DEFAULT_MAX_OUTSTANDING,
                 per_connection_limit: int = DEFAULT_PER_CONNECTION_LIMIT) -> None:
        if not isinstance(admission, EventAdmission):
            raise TypeError("Expected EventAdmission.")
        if not isinstance(handlers, Mapping):
            raise TypeError("Expected handler mapping.")
        copied = dict(handlers)
        if not copied or any(not is_identifier(name) or not callable(handler)
                             for name, handler in copied.items()):
            raise ValueError("Invalid job handler registry.")
        if not callable(assert_owner):
            raise ValueError("Owner guard is required.")
        for value in (worker_count, max_outstanding, per_connection_limit):
            if type(value) is not int or value < 1:
                raise ValueError("Pool limits must be positive integers.")
        if worker_count > max_outstanding or per_connection_limit > max_outstanding:
            raise ValueError("Worker and connection limits cannot exceed total capacity.")
        self._admission = admission
        self._handlers = MappingProxyType(copied)
        self._assert_owner = assert_owner
        self._worker_count = worker_count
        self._max_outstanding = max_outstanding
        self._per_connection_limit = per_connection_limit
        self._condition = threading.Condition(threading.Lock())
        self._state = PoolState.NEW
        self._queue: deque[WorkerJob] = deque()
        self._by_connection: dict[str, int] = {}
        self._threads: list[threading.Thread] = []
        self._live_workers = 0
        self._active_count = 0
        self._accepted_count = 0
        self._completed_count = 0
        self._admitted_count = 0
        self._failed_job_count = 0
        self._undelivered: list[UndeliveredCompletion] = []
        self._failure_type: str | None = None

    @property
    def state(self) -> PoolState:
        with self._condition:
            return self._state

    @property
    def is_alive(self) -> bool:
        with self._condition:
            return any(thread.is_alive() for thread in self._threads)

    @property
    def registered_operations(self) -> frozenset[str]:
        return frozenset(self._handlers)

    def snapshot(self) -> WorkerPoolSnapshot:
        with self._condition:
            queued = len(self._queue)
            return WorkerPoolSnapshot(
                self._state, queued, self._active_count,
                queued + self._active_count, self._accepted_count,
                self._completed_count, self._admitted_count,
                self._failed_job_count, len(self._undelivered),
                self._live_workers, self._failure_type,
            )

    def undelivered_completions(self) -> tuple[UndeliveredCompletion, ...]:
        with self._condition:
            return tuple(self._undelivered)

    def start(self) -> None:
        """Start all workers once, before accepting any jobs."""
        with self._condition:
            if self._state is not PoolState.NEW:
                raise RuntimeError("Worker pool cannot be restarted.")
            try:
                for index in range(self._worker_count):
                    thread = threading.Thread(target=self._run,
                        name=f"background-worker-{index + 1}", daemon=False)
                    thread.start()
                    self._threads.append(thread)
                    self._live_workers += 1
            except BaseException as error:
                self._state = PoolState.FAILED
                self._failure_type = type(error).__name__
                self._condition.notify_all()
                raise
            self._state = PoolState.RUNNING
            self._condition.notify_all()

    def submit(self, draft: JobDraft) -> JobSubmission:
        """Never wait for a free job slot; acquire only a short mutex."""
        if self._assert_owner() is not None:
            raise RuntimeError("Owner guard must return None or raise.")
        if type(draft) is not JobDraft:
            raise ValueError("Expected JobDraft.")
        with self._condition:
            if self._state is not PoolState.RUNNING:
                return JobSubmission(JobSubmitStatus.NOT_RUNNING)
            if draft.operation not in self._handlers:
                return JobSubmission(JobSubmitStatus.UNKNOWN_OPERATION)
            if len(self._queue) + self._active_count >= self._max_outstanding:
                return JobSubmission(JobSubmitStatus.FULL)
            connection_id = draft.connection_id
            if (connection_id is not None and
                    self._by_connection.get(connection_id, 0) >= self._per_connection_limit):
                return JobSubmission(JobSubmitStatus.CONNECTION_FULL)
            job_id = f"job-{self._accepted_count + 1}"
            if not is_identifier(job_id):
                raise OverflowError("Job identifier limit reached.")
            self._queue.append(WorkerJob(job_id, draft))
            self._accepted_count += 1
            if connection_id is not None:
                self._by_connection[connection_id] = self._by_connection.get(connection_id, 0) + 1
            self._condition.notify()
            return JobSubmission(JobSubmitStatus.ACCEPTED, job_id)

    def stop_accepting(self) -> bool:
        """Drain accepted jobs; does not seal EventAdmission."""
        with self._condition:
            if self._state is PoolState.NEW:
                self._state = PoolState.STOPPED
            elif self._state is PoolState.RUNNING:
                self._state = PoolState.DRAINING
            else:
                return False
            self._condition.notify_all()
            return True

    def join(self, timeout: float | None = None) -> bool:
        """Join using one shared time budget. Does not request shutdown."""
        if timeout is not None and (type(timeout) not in (int, float)
                or not 0 <= timeout <= threading.TIMEOUT_MAX or not math.isfinite(timeout)):
            raise ValueError("Invalid join timeout.")
        with self._condition:
            if self._state is PoolState.NEW:
                raise RuntimeError("Worker pool has not been started or stopped.")
            threads = tuple(self._threads)
        if threading.current_thread() in threads:
            raise RuntimeError("Worker cannot join its own pool.")
        deadline = None if timeout is None else time.monotonic() + timeout
        for thread in threads:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            thread.join(remaining)
        return not any(thread.is_alive() for thread in threads)

    def _take(self) -> WorkerJob | None:
        with self._condition:
            self._condition.wait_for(lambda: bool(self._queue) or self._state is not PoolState.RUNNING)
            if not self._queue:
                return None
            job = self._queue.popleft()
            self._active_count += 1
            return job

    def _execute(self, job: WorkerJob) -> EventDraft:
        metadata = dict(job_id=job.job_id, operation=job.operation,
                        session_generation=job.draft.session_generation)
        try:
            data = self._handlers[job.operation](job)
            # Handler must return an object, not a cursor or mutable domain model.
            if type(data) is not dict:
                raise TypeError("Job handler must return a dict.")
            payload = CompletionPayload(**metadata, succeeded=True, data=data)
        except WorkerJobRejected as error:
            payload = CompletionPayload(**metadata, succeeded=False, error_code=error.code)
        except BaseException as error:
            # No exception text, traceback, credentials, or input data in logs.
            LOGGER.warning("Background job failed: job=%s exception=%s",
                           job.job_id, type(error).__name__)
            payload = CompletionPayload(**metadata, succeeded=False,
                                        error_code=DraftErrorCode.INTERNAL_ERROR)
        return EventDraft(event_type=EventType.WORKER_COMPLETED,
                          connection_id=job.draft.connection_id, payload=payload)

    def _complete(self, job: WorkerJob, draft: EventDraft) -> None:
        # Never call admission while holding pool lock; avoid lock inversion.
        failure = None
        try:
            result = self._admission.admit(draft)
            if not result.accepted:
                failure = UndeliveredCompletion(draft, status=result.status)
        except BaseException as error:
            failure = UndeliveredCompletion(draft, exception_type=type(error).__name__)
        with self._condition:
            self._active_count -= 1
            self._completed_count += 1
            if not draft.payload.succeeded:
                self._failed_job_count += 1
            connection_id = job.draft.connection_id
            if connection_id is not None:
                count = self._by_connection[connection_id] - 1
                if count:
                    self._by_connection[connection_id] = count
                else:
                    del self._by_connection[connection_id]
            if failure is None:
                self._admitted_count += 1
            else:
                self._undelivered.append(failure)
                self._state = PoolState.FAILED
                if self._failure_type is None:
                    self._failure_type = failure.status.value if failure.status is not None else failure.exception_type
                self._condition.notify_all()
        if failure is not None:
            # Lifecycle must stop ordinary admissions and reconcile out of band.
            self._admission.stop_normal()
            LOGGER.error("Completion not admitted: job=%s status=%s exception=%s",
                         job.job_id, failure.status, failure.exception_type)

    def _run(self) -> None:
        try:
            while True:
                job = self._take()
                if job is None:
                    return
                self._complete(job, self._execute(job))
                # Release job data before an idle wait (may include credentials).
                del job
        except BaseException as error:
            # Defensive boundary for an internal pool failure (as opposed to
            # an operation error). Outstanding metadata may remain incomplete;
            # lifecycle must treat FAILED as fatal and must not replay jobs.
            with self._condition:
                self._state = PoolState.FAILED
                if self._failure_type is None:
                    self._failure_type = type(error).__name__
                self._condition.notify_all()
            self._admission.stop_normal()
            LOGGER.error("Background worker internal failure: exception=%s",
                         type(error).__name__)
        finally:
            with self._condition:
                self._live_workers -= 1
                if self._live_workers == 0 and self._state is PoolState.DRAINING:
                    self._state = PoolState.STOPPED
                self._condition.notify_all()
