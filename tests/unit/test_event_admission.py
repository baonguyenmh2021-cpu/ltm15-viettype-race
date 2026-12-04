"""LTM15 - VietType Race: N05.2 EventAdmission tests (20).

Run from repository root:
    python -m unittest tests.unit.test_event_admission -v
No sockets or database. Tests use the real N05.1 event models.
"""

import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from queue import Queue

from common.commands import ClientCommand
from common.protocol import DecodedMessage
from server.application.events import (
    ApplicationEvent, EventDraft, EventType, DisconnectPayload,
    ShutdownPayload, TimerPayload,
)
from server.application.event_admission import (
    AdmissionStatus, EventAdmission,
)


class FakeClock:
    def __init__(self, now=100):
        self.now = now

    def __call__(self):
        return self.now


class IncrementingClock:
    """Called only inside the admission lock."""

    def __init__(self):
        self.now = 0

    def __call__(self):
        self.now += 1
        return self.now


def command(index=1):
    return EventDraft.from_command(
        f"connection-{index}",
        DecodedMessage(ClientCommand.HELLO, {"req_id": f"q{index}", "version": "1.0"}),
    )


def finish(index=1):
    return EventDraft.from_command(
        f"connection-{index}",
        DecodedMessage(ClientCommand.FINISH, {
            "req_id": f"q{index}", "race_id": "race-1", "content": "Tiếng Việt",
        }),
    )


def disconnect(index=1):
    return EventDraft(event_type=EventType.DISCONNECT,
                      connection_id=f"connection-{index}",
                      payload=DisconnectPayload("Peer disconnected"))


def timer(deadline=100):
    return EventDraft(event_type=EventType.TIMER, connection_id=None,
                      payload=TimerPayload("timer-1", "RACE_TIMEOUT", "race-1", 1, deadline))


def shutdown():
    return EventDraft(event_type=EventType.SHUTDOWN, connection_id=None,
                      payload=ShutdownPayload())


class TestEventAdmission(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.admission = EventAdmission(3, 2, clock_ns=self.clock)

    def accept(self, draft, admission=None):
        target = self.admission if admission is None else admission
        result = target.admit(draft)
        self.assertTrue(result.accepted)
        self.assertIs(result.status, AdmissionStatus.ACCEPTED)
        self.assertIsInstance(result.event, ApplicationEvent)
        return result.event

    def reject(self, draft, status, admission=None):
        target = self.admission if admission is None else admission
        before = target.snapshot()
        result = target.admit(draft)
        self.assertIs(result.status, status)
        self.assertFalse(result.accepted)
        self.assertIsNone(result.event)
        after = target.snapshot()
        self.assertEqual(after.last_sequence, before.last_sequence)
        self.assertEqual(after.last_received_at_ns, before.last_received_at_ns)
        self.assertEqual(after.pending_count, before.pending_count)

    # EA01
    def test_default_capacity(self):
        a = EventAdmission()
        self.assertEqual(a.normal_capacity, 1024)
        self.assertEqual(a.control_reserve, 64)
        self.assertEqual(a.total_capacity, 1088)
        self.assertEqual(a.pending_count, 0)
        self.assertEqual(a.snapshot().last_sequence, 0)
        self.assertIsNone(a.snapshot().last_received_at_ns)

    # EA02
    def test_invalid_configuration(self):
        for bad in (0, -1, True, 1.5, "3", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    EventAdmission(normal_capacity=bad)
                with self.assertRaises(ValueError):
                    EventAdmission(control_reserve=bad)
        with self.assertRaises(ValueError):
            EventAdmission(clock_ns=None)

    # EA03
    def test_stamp_draft_and_preserve_payload(self):
        draft = command()
        event = self.accept(draft)
        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.received_at_ns, 100)
        self.assertIs(event.payload, draft.payload)
        self.assertEqual(event.connection_id, draft.connection_id)
        self.assertFalse(hasattr(draft, "sequence"))
        self.assertIs(self.admission.take_nowait(), event)
        self.assertIsNone(self.admission.take_nowait())
        self.assertEqual(self.admission.snapshot().last_sequence, 1)

    # EA04
    def test_reject_already_stamped_and_invalid_draft(self):
        stamped = self.accept(command())
        for invalid in (stamped, None, {}):
            with self.subTest(invalid=type(invalid)):
                with self.assertRaises(ValueError):
                    self.admission.admit(invalid)
        self.assertEqual(self.admission.pending_count, 1)
        self.assertEqual(self.admission.snapshot().last_sequence, 1)

    # EA05
    def test_normal_full_then_reuse_without_sequence_gap(self):
        for i in range(3):
            self.accept(command(i))
        self.reject(command(4), AdmissionStatus.NORMAL_FULL)
        self.assertEqual(self.admission.take_nowait().sequence, 1)
        self.assertEqual(self.accept(command(5)).sequence, 4)
        self.assertEqual([self.admission.take_nowait().sequence for _ in range(3)], [2, 3, 4])

    # EA06
    def test_control_reserve_is_same_fifo(self):
        drafts = [command(1), command(2), command(3), disconnect(1), shutdown()]
        accepted = [self.accept(d) for d in drafts]
        self.assertEqual(self.admission.pending_count, 5)
        self.assertEqual([self.admission.take_nowait() for _ in drafts], accepted)
        self.assertIsNone(self.admission.take_nowait())

    # EA07
    def test_controls_also_count_towards_normal_threshold(self):
        self.accept(disconnect(1))
        self.accept(disconnect(2))
        self.accept(command(3))
        self.reject(command(4), AdmissionStatus.NORMAL_FULL)
        self.accept(disconnect(5))
        self.assertEqual(self.admission.pending_count, 4)

    # EA08
    def test_control_overflow_latches_fail_closed_for_normal(self):
        for i in range(5):
            self.accept(disconnect(i))
        self.reject(shutdown(), AdmissionStatus.CONTROL_FULL)
        snapshot = self.admission.snapshot()
        self.assertTrue(snapshot.control_overflowed)
        self.assertFalse(snapshot.accepting_normal)
        self.assertFalse(snapshot.sealed)
        for _ in range(5):
            self.admission.take_nowait()
        self.reject(command(), AdmissionStatus.NORMAL_STOPPED)
        self.assertEqual(self.accept(shutdown()).sequence, 6)
        self.assertTrue(self.admission.snapshot().control_overflowed)

    # EA09
    def test_timer_before_deadline_rejected_then_admitted(self):
        self.clock.now = 99
        self.reject(timer(100), AdmissionStatus.NOT_DUE)
        self.clock.now = 100
        event = self.accept(timer(100))
        self.assertEqual((event.sequence, event.received_at_ns), (1, 100))

    # EA10
    def test_early_timer_does_not_trigger_control_overload(self):
        for i in range(5):
            self.accept(disconnect(i))
        self.reject(timer(101), AdmissionStatus.NOT_DUE)
        self.assertFalse(self.admission.snapshot().control_overflowed)
        self.assertTrue(self.admission.snapshot().accepting_normal)

    # EA11
    def test_finish_before_timeout_preserves_admission_order(self):
        self.clock.now = 98
        first = self.accept(finish(1))
        self.clock.now = 99
        second = self.accept(finish(2))
        self.clock.now = 100
        timeout = self.accept(timer(100))
        self.assertEqual([self.admission.take_nowait() for _ in range(3)],
                         [first, second, timeout])
        self.assertEqual([e.received_at_ns for e in (first, second, timeout)], [98, 99, 100])
        self.assertEqual(first.payload.command, ClientCommand.FINISH)
        self.assertIs(timeout.event_type, EventType.TIMER)

    # EA12
    def test_equal_timestamps_sequence_breaks_ties(self):
        first = self.accept(command(1))
        second = self.accept(command(2))
        self.assertEqual(first.received_at_ns, second.received_at_ns)
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        self.assertIs(self.admission.take_nowait(), first)
        self.assertIs(self.admission.take_nowait(), second)

    # EA13
    def test_invalid_and_backwards_clock_are_atomic(self):
        self.accept(command())
        baseline = self.admission.snapshot()
        for bad in (True, -1, 1.5, None):
            self.clock.now = bad
            with self.assertRaises(ValueError):
                self.admission.admit(command(2))
            self.assertEqual(self.admission.snapshot(), baseline)
        self.clock.now = 99
        with self.assertRaises(RuntimeError):
            self.admission.admit(command(2))
        self.assertEqual(self.admission.snapshot(), baseline)
        self.clock.now = 101
        self.assertEqual(self.accept(command(2)).sequence, 2)

    # EA14
    def test_stop_normal_preserves_controls_and_existing_events(self):
        first = self.accept(command())
        self.assertTrue(self.admission.stop_normal())
        self.assertFalse(self.admission.stop_normal())
        self.reject(command(2), AdmissionStatus.NORMAL_STOPPED)
        control = self.accept(disconnect())
        self.assertEqual([self.admission.take_nowait(), self.admission.take_nowait()],
                         [first, control])

    # EA15
    def test_seal_rejects_all_and_preserves_drain(self):
        first = self.accept(command())
        second = self.accept(shutdown())
        self.assertTrue(self.admission.seal())
        self.assertFalse(self.admission.seal())
        self.reject(command(2), AdmissionStatus.SEALED)
        self.reject(disconnect(), AdmissionStatus.SEALED)
        self.assertIs(self.admission.take(), first)
        self.assertIs(self.admission.take(), second)
        self.assertIsNone(self.admission.take())
        self.assertTrue(self.admission.snapshot().sealed)

    # EA16
    def test_take_timeout_and_invalid_timeout(self):
        self.assertIsNone(self.admission.take(timeout=0.02))
        for bad in (-1, True, "1", float("nan"), float("inf"), threading.TIMEOUT_MAX * 2):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.admission.take(bad)
        self.assertEqual(self.admission.pending_count, 0)

    # EA17
    def test_consumer_wakes_on_admission(self):
        started = threading.Event()
        output = Queue()

        def consume():
            started.set()
            output.put(self.admission.take(timeout=3))

        worker = threading.Thread(target=consume, daemon=True)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            event = self.accept(command())
            self.assertIs(output.get(timeout=3), event)
        finally:
            self.admission.seal()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    # EA18
    def test_consumer_wakes_on_seal(self):
        started = threading.Event()
        output = Queue()

        def consume():
            started.set()
            output.put(self.admission.take())

        worker = threading.Thread(target=consume, daemon=True)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            self.admission.seal()
            self.assertIsNone(output.get(timeout=3))
        finally:
            self.admission.seal()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    # EA19
    def test_concurrent_producers_capacity_and_atomic_order(self):
        producers = 8
        per_producer = 20
        a = EventAdmission(100, 8, clock_ns=IncrementingClock())
        barrier = threading.Barrier(producers)

        def produce(worker_id):
            barrier.wait(timeout=5)
            return [a.admit(command(worker_id * per_producer + n))
                    for n in range(per_producer)]

        with ThreadPoolExecutor(max_workers=producers) as pool:
            batches = list(pool.map(produce, range(producers)))
        results = [result for batch in batches for result in batch]
        accepted = [r.event for r in results if r.accepted]
        rejected = [r for r in results if not r.accepted]
        self.assertEqual(len(accepted), 100)
        self.assertEqual(len(rejected), 60)
        self.assertTrue(all(r.status is AdmissionStatus.NORMAL_FULL for r in rejected))
        drained = [a.take_nowait() for _ in range(100)]
        self.assertEqual(drained, sorted(accepted, key=lambda e: e.sequence))
        self.assertEqual([e.sequence for e in drained], list(range(1, 101)))
        self.assertEqual([e.received_at_ns for e in drained], list(range(1, 101)))
        self.assertIsNone(a.take_nowait())
        self.assertEqual(a.snapshot().last_sequence, 100)

    # EA20
    def test_live_single_consumer_and_mixed_producers(self):
        producers = 4
        per_producer = 32
        total = producers * per_producer
        a = EventAdmission(total, 8, clock_ns=IncrementingClock())
        barrier = threading.Barrier(producers)
        drained = []
        errors = Queue()

        def consume():
            try:
                while True:
                    event = a.take()
                    if event is None:
                        return
                    drained.append(event)
            except BaseException as error:
                errors.put(error)

        def produce(worker_id):
            barrier.wait(timeout=5)
            results = []
            for n in range(per_producer):
                index = worker_id * per_producer + n
                results.append(a.admit(disconnect(index) if n % 4 == 0 else command(index)))
            return results

        consumer = threading.Thread(target=consume, daemon=True)
        consumer.start()
        try:
            with ThreadPoolExecutor(max_workers=producers) as pool:
                batches = list(pool.map(produce, range(producers)))
        finally:
            a.seal()
            consumer.join(5)
        self.assertFalse(consumer.is_alive())
        self.assertTrue(errors.empty())
        results = [r for batch in batches for r in batch]
        self.assertTrue(all(r.accepted for r in results))
        self.assertEqual(len(drained), total)
        self.assertEqual(drained, sorted((r.event for r in results), key=lambda e: e.sequence))
        self.assertEqual([e.sequence for e in drained], list(range(1, total + 1)))
        self.assertEqual([e.received_at_ns for e in drained], list(range(1, total + 1)))
        self.assertEqual(sum(e.is_control for e in drained), total // 4)
        snapshot = a.snapshot()
        self.assertEqual(snapshot.pending_count, 0)
        self.assertFalse(snapshot.control_overflowed)
        with self.assertRaises(FrozenInstanceError):
            snapshot.pending_count = 1


if __name__ == "__main__":
    unittest.main()
