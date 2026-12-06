"""Unit tests for the monotonic Scheduler."""

import time
import unittest

from server.application.event_admission import EventAdmission
from server.application.events import EventType
from server.application.scheduler import Scheduler


class _ManualClock:
    def __init__(self, initial_ns: int = 1_000_000_000) -> None:
        self.now_ns = initial_ns

    def __call__(self) -> int:
        return self.now_ns


class TestScheduler(unittest.TestCase):
    def test_schedule_respects_deadline_and_admits_timer_event(self) -> None:
        clock = _ManualClock(5_000_000_000)
        admission = EventAdmission(clock_ns=clock)
        scheduler = Scheduler(admission, clock_ns=clock)

        scheduler.schedule(
            timer_kind="ROOM_WAIT",
            target_id="room1",
            generation=1,
            delay_ns=500_000_000,
        )
        self.assertEqual(scheduler.pending_count(), 1)

        clock.now_ns = 5_499_999_999
        self.assertEqual(scheduler.tick(), 0)
        self.assertEqual(scheduler.pending_count(), 1)

        clock.now_ns = 5_500_000_000
        self.assertEqual(scheduler.tick(), 1)
        self.assertEqual(scheduler.pending_count(), 0)

        event = admission.take()
        self.assertIsNotNone(event)
        self.assertEqual(event.event_type, EventType.TIMER)
        self.assertEqual(event.payload.timer_kind, "ROOM_WAIT")
        self.assertEqual(event.payload.target_id, "room1")
        self.assertEqual(event.payload.generation, 1)
        self.assertGreaterEqual(event.received_at_ns, event.payload.deadline_ns)

    def test_reschedule_replaces_existing_timer_and_cancel_clears_it(self) -> None:
        clock = _ManualClock(1_000_000)
        admission = EventAdmission(clock_ns=clock)
        scheduler = Scheduler(admission, clock_ns=clock)

        scheduler.schedule(
            timer_kind="ROOM_WAIT", target_id="room1", generation=1, delay_ns=100,
        )
        scheduler.schedule(
            timer_kind="ROOM_WAIT", target_id="room1", generation=2, delay_ns=500,
        )
        self.assertEqual(scheduler.pending_count(), 1)

        clock.now_ns = 1_000_200
        self.assertEqual(scheduler.tick(), 0)

        self.assertTrue(scheduler.cancel(timer_kind="ROOM_WAIT", target_id="room1"))
        self.assertEqual(scheduler.pending_count(), 0)

        clock.now_ns = 1_001_000
        self.assertEqual(scheduler.tick(), 0)

    def test_background_thread_fires_and_stops_cleanly(self) -> None:
        admission = EventAdmission()
        scheduler = Scheduler(admission)
        scheduler.start()
        self.addCleanup(lambda: (scheduler.stop(), scheduler.join(2)))
        self.assertTrue(scheduler.ready.wait(2))

        scheduler.schedule(
            timer_kind="RACE_COUNTDOWN",
            target_id="race1",
            generation=1,
            delay_ns=20_000_000,
        )
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if admission.snapshot().pending_count >= 1:
                break
            time.sleep(0.01)

        self.assertEqual(admission.snapshot().pending_count, 1)
        event = admission.take()
        self.assertEqual(event.payload.target_id, "race1")

        scheduler.stop()
        self.assertTrue(scheduler.join(2))


if __name__ == "__main__":
    unittest.main()
