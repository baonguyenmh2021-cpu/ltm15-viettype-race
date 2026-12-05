"""LTM15 - VietType Race: N05.3 coordinator tests (24 unittest cases).

Uses real N05.1/N05.2 models, condition variables and threads. No sockets,
database or business services. Stub handlers record observable effects.
Run: python -m unittest tests.unit.test_application_coordinator -v
"""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from common.commands import ClientCommand
from common.error_codes import DraftErrorCode
from common.protocol import DecodedMessage, ProtocolError
from server.application.coordinator import (
    ApplicationCoordinator, CoordinatorState, FailureStage,
)
from server.application.event_admission import EventAdmission, AdmissionStatus
from server.application.events import (
    ApplicationEvent, EventDraft, EventType, ConnectedPayload, DisconnectPayload,
    TimerPayload, CompletionPayload, ShutdownPayload,
)

WAIT = 5.0


def command(request_id="q1"):
    return EventDraft.from_command(
        "connection-1", DecodedMessage(ClientCommand.HELLO,
                                         {"req_id": request_id, "version": "1.0"}),
    )


def finish(request_id="q1"):
    return EventDraft.from_command(
        "connection-1", DecodedMessage(ClientCommand.FINISH,
                                         {"req_id": request_id, "race_id": "race-1", "content": "Việt Nam"}),
    )


def disconnect():
    return EventDraft(event_type=EventType.DISCONNECT, connection_id="connection-1",
                      payload=DisconnectPayload("Peer disconnected"))


def shutdown():
    return EventDraft(event_type=EventType.SHUTDOWN, connection_id=None,
                      payload=ShutdownPayload())


def timer(deadline=0):
    return EventDraft(event_type=EventType.TIMER, connection_id=None,
                      payload=TimerPayload("timer-1", "RACE_TIMEOUT", "race-1", 1, deadline))


class TestApplicationCoordinator(unittest.TestCase):
    def setUp(self):
        self.admission = EventAdmission(normal_capacity=100, control_reserve=10)
        self.seen = []
        self.handlers = {kind: self.record for kind in EventType}
        self.coordinator = None

    def record(self, event):
        self.seen.append((event, threading.get_ident()))

    def create(self, admission=None, handlers=None):
        if admission is not None:
            self.admission = admission
        coordinator = ApplicationCoordinator(
            self.admission, self.handlers if handlers is None else handlers,
        )
        self.coordinator = coordinator
        self.addCleanup(self.cleanup, coordinator, self.admission)
        return coordinator

    def cleanup(self, coordinator, admission):
        admission.seal()
        if coordinator.state is not CoordinatorState.NEW:
            self.assertTrue(coordinator.join(WAIT), "Coordinator did not terminate")

    def admit(self, draft):
        result = self.admission.admit(draft)
        self.assertIs(result.status, AdmissionStatus.ACCEPTED)
        return result.event

    def drain(self, coordinator):
        self.admission.seal()
        self.assertTrue(coordinator.join(WAIT))
        self.assertIs(coordinator.state, CoordinatorState.STOPPED)
        self.assertEqual(self.admission.pending_count, 0)

    def test_initial_snapshot(self):
        c = self.create()
        snap = c.snapshot()
        self.assertIs(snap.state, CoordinatorState.NEW)
        self.assertEqual(snap.processed_count, 0)
        self.assertEqual(snap.last_processed_sequence, 0)
        self.assertIsNone(snap.last_received_at_ns)
        self.assertIsNone(snap.in_flight_sequence)
        self.assertFalse(snap.shutdown_seen)
        self.assertIsNone(snap.failure)
        self.assertFalse(c.is_alive)
        with self.assertRaises(FrozenInstanceError):
            snap.processed_count = 99

    def test_invalid_handler_contract(self):
        for handlers in ({}, {**self.handlers, "EXTRA": self.record},
                         {key.value: value for key, value in self.handlers.items()},
                         {**self.handlers, EventType.COMMAND: None}):
            with self.subTest(handlers=tuple(handlers)):
                with self.assertRaises(ValueError):
                    ApplicationCoordinator(self.admission, handlers)
        with self.assertRaises(TypeError):
            ApplicationCoordinator(self.admission, [])
        with self.assertRaises(TypeError):
            ApplicationCoordinator(None, self.handlers)

    def test_handler_mapping_is_detached(self):
        c = self.create()
        self.handlers[EventType.COMMAND] = lambda event: self.fail("Mutated mapping used")
        event = self.admit(command())
        c.start()
        self.drain(c)
        self.assertEqual([item[0] for item in self.seen], [event])

    def test_start_once(self):
        c = self.create()
        c.start()
        with self.assertRaises(RuntimeError):
            c.start()
        self.drain(c)
        with self.assertRaises(RuntimeError):
            c.start()

    def test_competing_coordinator_rejected(self):
        c = self.create()
        other = ApplicationCoordinator(self.admission, self.handlers)
        c.start()
        with self.assertRaises(RuntimeError):
            other.start()
        self.assertIs(other.state, CoordinatorState.NEW)
        self.drain(c)
        with self.assertRaises(RuntimeError):
            other.start()

    def test_join_contract(self):
        c = self.create()
        with self.assertRaises(RuntimeError):
            c.join(0)
        for invalid in (-1, True, float("nan"), float("inf"), "1"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    c.join(invalid)
        c.start()
        self.assertFalse(c.join(0))
        self.drain(c)
        self.assertTrue(c.join(0))

    def test_empty_sealed_queue_stops(self):
        c = self.create()
        self.admission.seal()
        c.start()
        self.drain(c)
        self.assertEqual(c.snapshot().processed_count, 0)

    def test_waiting_consumer_wakes_on_event(self):
        handled = threading.Event()
        def handler(event):
            self.record(event)
            handled.set()
        self.handlers[EventType.COMMAND] = handler
        c = self.create()
        c.start()
        event = self.admit(command())
        self.assertTrue(handled.wait(WAIT))
        self.drain(c)
        self.assertEqual([item[0] for item in self.seen], [event])

    def test_waiting_consumer_wakes_on_seal(self):
        c = self.create()
        c.start()
        self.drain(c)
        self.assertFalse(c.is_alive)

    def test_all_eight_event_types_route_correctly(self):
        routed = []
        def make_handler(kind):
            def handler(event):
                self.assertIs(event.event_type, kind)
                routed.append(kind)
            return handler
        handlers = {kind: make_handler(kind) for kind in EventType}
        c = self.create(handlers=handlers)
        drafts = [
            EventDraft(event_type=EventType.CONNECTED, connection_id="connection-1",
                       payload=ConnectedPayload("127.0.0.1", 9000)),
            command(),
            EventDraft.from_protocol_error("connection-1", ProtocolError(DraftErrorCode.INVALID_MESSAGE, "bad frame")),
            disconnect(), timer(),
            EventDraft(event_type=EventType.WORKER_COMPLETED, connection_id=None,
                       payload=CompletionPayload("job-1", "auth", True)),
            EventDraft(event_type=EventType.PERSISTENCE_COMPLETED, connection_id=None,
                       payload=CompletionPayload("job-2", "save", True)),
            shutdown(),
        ]
        for draft in drafts:
            self.admit(draft)
        c.start()
        self.drain(c)
        self.assertEqual(routed, [draft.event_type for draft in drafts])
        self.assertEqual(c.snapshot().processed_count, 8)

    def test_fifo_across_control_reserve(self):
        c = self.create(EventAdmission(normal_capacity=2, control_reserve=2))
        expected = [self.admit(command("q1")), self.admit(command("q2")),
                    self.admit(disconnect()), self.admit(shutdown())]
        c.start()
        self.drain(c)
        self.assertEqual([item[0] for item in self.seen], expected)
        self.assertEqual(c.snapshot().last_processed_sequence, 4)

    def test_finish_before_timer_and_equal_timestamp(self):
        c = self.create(EventAdmission(clock_ns=lambda: 100))
        first = self.admit(finish("q1"))
        second = self.admit(timer(100))
        third = self.admit(finish("q2"))
        c.start()
        self.drain(c)
        self.assertEqual([item[0] for item in self.seen], [first, second, third])
        self.assertEqual(c.snapshot().last_received_at_ns, 100)

    def test_only_owner_thread_executes_handlers(self):
        def handler(event):
            c.assert_owner_thread()
            self.record(event)
        self.handlers[EventType.COMMAND] = handler
        c = self.create()
        with self.assertRaises(RuntimeError):
            c.assert_owner_thread()
        for i in range(10):
            self.admit(command(f"q{i}"))
        c.start()
        self.drain(c)
        thread_ids = {thread_id for _, thread_id in self.seen}
        self.assertEqual(len(thread_ids), 1)
        self.assertNotIn(threading.get_ident(), thread_ids)
        self.assertEqual(len(self.seen), 10)

    def test_handler_can_admit_followup_without_deadlock(self):
        def handler(event):
            self.record(event)
            self.assertTrue(self.admission.admit(disconnect()).accepted)
            # Seal only after the last producer is done (here the handler).
            self.admission.seal()
        self.handlers[EventType.COMMAND] = handler
        c = self.create()
        self.admit(command())
        c.start()
        self.assertTrue(c.join(WAIT))
        self.assertIs(c.state, CoordinatorState.STOPPED)
        self.assertEqual([event.event_type for event, _ in self.seen],
                         [EventType.COMMAND, EventType.DISCONNECT])

    def test_in_flight_snapshot_and_producer_progress(self):
        entered = threading.Event()
        release = threading.Event()
        def handler(event):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError("Test release timed out")
            self.record(event)
        self.handlers[EventType.COMMAND] = handler
        c = self.create()
        self.addCleanup(release.set)
        self.admit(command())
        c.start()
        try:
            self.assertTrue(entered.wait(WAIT))
            snap = c.snapshot()
            self.assertEqual(snap.in_flight_sequence, 1)
            self.assertEqual(snap.processed_count, 0)
            self.admit(disconnect())
            self.assertEqual(self.admission.pending_count, 1)
            self.assertFalse(c.join(0))
        finally:
            release.set()
        self.drain(c)
        self.assertEqual(c.snapshot().processed_count, 2)
        self.assertIsNone(c.snapshot().in_flight_sequence)

    def test_shutdown_stops_normal_but_allows_controls(self):
        handled = threading.Event()
        def handler(event):
            self.record(event)
            handled.set()
        self.handlers[EventType.SHUTDOWN] = handler
        c = self.create()
        self.admit(shutdown())
        c.start()
        self.assertTrue(handled.wait(WAIT))
        self.assertIs(self.admission.admit(command()).status, AdmissionStatus.NORMAL_STOPPED)
        self.assertFalse(self.admission.snapshot().sealed)
        self.admit(disconnect())
        self.drain(c)
        self.assertTrue(c.snapshot().shutdown_seen)
        self.assertEqual([e.event_type for e, _ in self.seen],
                         [EventType.SHUTDOWN, EventType.DISCONNECT])

    def test_shutdown_does_not_discard_already_admitted_commands(self):
        c = self.create()
        expected = [self.admit(shutdown()), self.admit(command()), self.admit(disconnect())]
        c.start()
        self.drain(c)
        self.assertEqual([e for e, _ in self.seen], expected)

    def test_fatal_handler_failure_keeps_remaining_queue(self):
        def handler(event):
            raise RuntimeError("private credentials must not appear")
        self.handlers[EventType.COMMAND] = handler
        c = self.create()
        self.admit(disconnect())
        bad = self.admit(command())
        remaining = self.admit(disconnect())
        with self.assertLogs("server.application.coordinator", level="ERROR") as logs:
            c.start()
            self.assertTrue(c.join(WAIT))
        snap = c.snapshot()
        self.assertIs(snap.state, CoordinatorState.FAILED)
        self.assertEqual(snap.processed_count, 1)
        self.assertEqual(snap.last_processed_sequence, 1)
        self.assertIsNone(snap.in_flight_sequence)
        self.assertIs(snap.failure.stage, FailureStage.HANDLER)
        self.assertEqual(snap.failure.sequence, bad.sequence)
        self.assertIs(snap.failure.event_type, EventType.COMMAND)
        self.assertEqual(snap.failure.exception_type, "RuntimeError")
        self.assertNotIn("private credentials", " ".join(logs.output))
        self.assertTrue(self.admission.snapshot().sealed)
        self.assertEqual(self.admission.pending_count, 1)
        self.assertEqual(self.admission.take_nowait(), remaining)
        self.assertEqual(len(self.seen), 1)

    def test_sequence_gap_detected(self):
        c = self.create()
        self.admit(command("q1"))
        self.admit(command("q2"))
        # Simulate a prohibited second consumer before startup.
        self.admission.take_nowait()
        with self.assertLogs("server.application.coordinator", level="ERROR"):
            c.start()
            self.assertTrue(c.join(WAIT))
        self.assertIs(c.state, CoordinatorState.FAILED)
        self.assertIs(c.snapshot().failure.stage, FailureStage.ORDERING)
        self.assertEqual(c.snapshot().failure.sequence, 2)
        self.assertEqual(self.seen, [])

    def test_missing_last_event_detected_when_sealed(self):
        c = self.create()
        self.admit(command())
        self.admission.take_nowait()
        self.admission.seal()
        with self.assertLogs("server.application.coordinator", level="ERROR"):
            c.start()
            self.assertTrue(c.join(WAIT))
        self.assertIs(c.snapshot().failure.stage, FailureStage.ORDERING)
        self.assertIsNone(c.snapshot().failure.sequence)
        self.assertIs(c.state, CoordinatorState.FAILED)

    def test_timestamp_regression_detected(self):
        c = self.create()
        first = ApplicationEvent.from_draft(command(), sequence=1, received_at_ns=100)
        second = ApplicationEvent.from_draft(command("q2"), sequence=2, received_at_ns=99)
        # Fault injection only: real admission rejects clock regressions.
        with patch.object(self.admission, "take", side_effect=[first, second]), \
                self.assertLogs("server.application.coordinator", level="ERROR"):
            c.start()
            self.assertTrue(c.join(WAIT))
        self.assertIs(c.snapshot().failure.stage, FailureStage.ORDERING)
        self.assertEqual(c.snapshot().last_processed_sequence, 1)
        self.assertEqual([e for e, _ in self.seen], [first])

    def test_take_failure_is_fatal(self):
        c = self.create()
        with patch.object(self.admission, "take", side_effect=RuntimeError("injected")), \
                self.assertLogs("server.application.coordinator", level="ERROR"):
            c.start()
            self.assertTrue(c.join(WAIT))
        self.assertIs(c.snapshot().failure.stage, FailureStage.TAKE)
        self.assertTrue(self.admission.snapshot().sealed)

    def test_start_failure_is_fatal(self):
        c = self.create()
        self.admit(command())
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("injected")):
            with self.assertRaises(RuntimeError):
                c.start()
        self.assertIs(c.state, CoordinatorState.FAILED)
        self.assertIs(c.snapshot().failure.stage, FailureStage.STARTUP)
        self.assertTrue(c.join(0))
        self.assertTrue(self.admission.snapshot().sealed)
        self.assertEqual(self.admission.pending_count, 1)

    def test_concurrent_producers_single_consumer(self):
        c = self.create(EventAdmission(normal_capacity=160, control_reserve=8))
        barrier = threading.Barrier(8)
        def produce(index):
            barrier.wait(WAIT)
            return [self.admission.admit(command(f"q{index}-{i}")) for i in range(20)]
        c.start()
        with ThreadPoolExecutor(max_workers=8) as executor:
            batches = list(executor.map(produce, range(8)))
        accepted = [r.event for batch in batches for r in batch if r.accepted]
        self.assertEqual(len(accepted), 160)
        self.drain(c)
        events = [e for e, _ in self.seen]
        self.assertEqual(events, sorted(accepted, key=lambda event: event.sequence))
        self.assertEqual([e.sequence for e in events], list(range(1, 161)))
        self.assertEqual(len({thread_id for _, thread_id in self.seen}), 1)
        self.assertEqual(len({e.payload.request_id for e in events}), 160)
        self.assertEqual(c.snapshot().processed_count, 160)
        self.assertIsNone(c.snapshot().failure)


if __name__ == "__main__":
    unittest.main()
