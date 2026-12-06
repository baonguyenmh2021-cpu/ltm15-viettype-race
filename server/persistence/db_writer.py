"""Single-thread database writer processing RacePersistenceJob sequentially."""

import logging
import queue
import threading
import time
from collections.abc import Callable

from common.error_codes import ErrorCode
from server.application.event_admission import EventAdmission
from server.application.events import CompletionPayload, EventDraft, EventType
from server.persistence.jobs import RacePersistenceJob
from server.repositories.race_repository import RaceConstraintViolation, RaceStoreUnavailable


LOGGER = logging.getLogger(__name__)
DEFAULT_PERSISTENCE_CAPACITY = 256
MAX_PERSISTENCE_RETRIES = 2


class DbWriter:
    """Sequential background DB writer emitting PERSISTENCE_COMPLETED events."""

    def __init__(
        self,
        admission: EventAdmission,
        save_fn: Callable[[RacePersistenceJob], None],
        *,
        capacity: int = DEFAULT_PERSISTENCE_CAPACITY,
        max_retries: int = MAX_PERSISTENCE_RETRIES,
    ) -> None:
        self._admission = admission
        self._save_fn = save_fn
        self._queue: queue.Queue[RacePersistenceJob | None] = queue.Queue(maxsize=capacity)
        self._max_retries = max_retries
        self._stop_requested = False
        self._thread: threading.Thread | None = None
        self.ready = threading.Event()

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("DbWriter already started.")
        self._thread = threading.Thread(target=self._run, name="db-writer", daemon=False)
        self._thread.start()

    def submit(self, job: RacePersistenceJob) -> bool:
        if self._stop_requested:
            return False
        try:
            self._queue.put_nowait(job)
            return True
        except queue.Full:
            LOGGER.error("Persistence queue full; race=%s could not be queued", job.race_id)
            return False

    def stop(self) -> None:
        self._stop_requested = True
        try:
            self._queue.put(None, timeout=0.5)
        except queue.Full:
            pass

    def join(self, timeout: float | None = None) -> bool:
        thread = self._thread
        if thread is None or thread.ident is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def _run(self) -> None:
        self.ready.set()
        while True:
            job = self._queue.get()
            if job is None:
                return
            succeeded = False
            error_code: ErrorCode | None = None
            for attempt in range(self._max_retries + 1):
                try:
                    self._save_fn(job)
                    succeeded = True
                    error_code = None
                    break
                except RaceConstraintViolation:
                    LOGGER.error("Persistence constraint violation for race=%s", job.race_id)
                    error_code = ErrorCode.PERSISTENCE_FAILED
                    break
                except RaceStoreUnavailable:
                    LOGGER.warning(
                        "Persistence unavailable for race=%s (attempt %d/%d)",
                        job.race_id, attempt + 1, self._max_retries + 1,
                    )
                    error_code = ErrorCode.DATABASE_UNAVAILABLE
                    if attempt < self._max_retries:
                        time.sleep(0.05 * (attempt + 1))
                except Exception:
                    LOGGER.exception("Unexpected persistence error for race=%s", job.race_id)
                    error_code = ErrorCode.PERSISTENCE_FAILED
                    break

            payload = CompletionPayload(
                job_id=job.job_id,
                operation="SAVE_RACE",
                succeeded=succeeded,
                data={"race_id": job.race_id} if succeeded else {},
                error_code=error_code,
            )
            self._admission.admit(
                EventDraft(
                    event_type=EventType.PERSISTENCE_COMPLETED,
                    connection_id=None,
                    payload=payload,
                )
            )
