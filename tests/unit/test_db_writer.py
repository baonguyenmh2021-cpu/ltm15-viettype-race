"""Unit tests for DbWriter sequential transactions and retry behavior."""

import time
import unittest
from datetime import UTC, datetime

from common.enums import ParticipantState
from common.error_codes import ErrorCode
from server.application.event_admission import EventAdmission
from server.application.events import EventType
from server.persistence.db_writer import DbWriter
from server.persistence.jobs import PlayerResultRecord, RacePersistenceJob
from server.repositories.race_repository import RaceStoreUnavailable


def _sample_job(race_id: str = "race-1") -> RacePersistenceJob:
    now = datetime.now(UTC)
    return RacePersistenceJob(
        job_id="job-1",
        race_id=race_id,
        text_version_id="v1",
        started_at=now,
        ended_at=now,
        participant_count=2,
        end_reason="ALL_TERMINAL",
        player_results=(
            PlayerResultRecord(
                session_id="s1",
                account_id=10,
                status=ParticipantState.COMPLETED,
                rank=1,
                correct_chars=60,
                duration_ns=15_000_000_000,
                finished_at=now,
                dnf_reason=None,
            ),
        ),
        player_session_ids=("s1",),
    )


class TestDbWriter(unittest.TestCase):
    def test_retries_transient_error_and_admits_saved_completion(self) -> None:
        attempts = []

        def flaky_save(job: RacePersistenceJob) -> None:
            attempts.append(job.race_id)
            if len(attempts) == 1:
                raise RaceStoreUnavailable("temporary")

        admission = EventAdmission()
        writer = DbWriter(admission, flaky_save, max_retries=2)
        writer.start()
        self.addCleanup(lambda: (writer.stop(), writer.join(2)))
        self.assertTrue(writer.ready.wait(2))

        self.assertTrue(writer.submit(_sample_job()))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if admission.snapshot().pending_count >= 1:
                break
            time.sleep(0.01)

        event = admission.take()
        self.assertIsNotNone(event)
        self.assertEqual(event.event_type, EventType.PERSISTENCE_COMPLETED)
        self.assertTrue(event.payload.succeeded)
        self.assertEqual(event.payload.data["race_id"], "race-1")
        self.assertEqual(len(attempts), 2)

    def test_emits_failed_completion_when_retries_exhausted(self) -> None:
        def failing_save(_job: RacePersistenceJob) -> None:
            raise RaceStoreUnavailable("down")

        admission = EventAdmission()
        writer = DbWriter(admission, failing_save, max_retries=1)
        writer.start()
        self.addCleanup(lambda: (writer.stop(), writer.join(2)))
        self.assertTrue(writer.ready.wait(2))

        self.assertTrue(writer.submit(_sample_job("race-fail")))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if admission.snapshot().pending_count >= 1:
                break
            time.sleep(0.01)

        event = admission.take()
        self.assertIsNotNone(event)
        self.assertFalse(event.payload.succeeded)
        self.assertEqual(event.payload.error_code, ErrorCode.DATABASE_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
