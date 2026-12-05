"""LTM15 N05.8: lifecycle unit/component tests (real coordinator and pool).
Author: Nguyen
No real network or database adapter is needed. Bounded waits and gates make
thread scheduling deterministic; cleanup releases every test gate.
"""
import threading
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from common.commands import ClientCommand
from common.protocol import DecodedMessage
from server.application.coordinator import ApplicationCoordinator, CoordinatorState
from server.application.event_admission import AdmissionStatus, EventAdmission
from server.application.events import EventDraft, EventType, DisconnectPayload
from server.application.lifecycle import ApplicationLifecycle, LifecycleState
from server.application.worker_pool import BackgroundWorkerPool, JobDraft, PoolState


def command(req_id="q1"):
    return EventDraft.from_command("client-1", DecodedMessage(
        ClientCommand.HELLO, {"req_id": req_id, "version": "1.0"}))


def disconnected(connection_id="client-1"):
    return EventDraft(event_type=EventType.DISCONNECT,
                      connection_id=connection_id, payload=DisconnectPayload("test close"))


class TestApplicationLifecycle(unittest.TestCase):
    def make(self, *, admission=None, handlers=None, operations=None,
             start=None, stop=None, quiesce=None, disconnect=None, capacity=50):
        a = admission if admission is not None else EventAdmission()
        trace = []
        handled = []

        def record(event):
            handled.append(event)

        mapping = dict.fromkeys(EventType, record)
        mapping.update(handlers or {})
        c = ApplicationCoordinator(a, mapping)
        p = BackgroundWorkerPool(a, operations or {"read": lambda job: job.copy_data()},
                                 assert_owner=c.assert_owner_thread)
        l = ApplicationLifecycle(a, c, p,
            start_producers=start if start is not None else lambda: trace.append("start"),
            stop_ingress=stop if stop is not None else lambda: trace.append("stop"),
            quiesce_producers=quiesce if quiesce is not None else lambda remaining: (trace.append("quiesce") or True),
            disconnect=disconnect if disconnect is not None else lambda cid, reason: trace.append((cid, reason)),
            disconnect_capacity=capacity)

        def cleanup():
            if l.report is None:
                l.shutdown(2)
            # A timed-out lifecycle is terminal, but tests must release gates
            # and join the real threads to avoid leaking them into other tests.
            p.stop_accepting()
            a.seal()
            if p.state is not PoolState.NEW:
                self.assertTrue(p.join(3))
            if c.state is not CoordinatorState.NEW:
                self.assertTrue(c.join(3))

        self.addCleanup(cleanup)
        return l, a, c, p, trace, handled

    def assert_issue(self, report, stage, code):
        self.assertIn((stage, code), [(i.stage, i.code) for i in report.issues])
        self.assertFalse(report.clean)

    # LC01
    def test_new_and_configuration(self):
        l, a, c, p, _, _ = self.make()
        self.assertEqual(l.state, LifecycleState.NEW)
        self.assertIsNone(l.report)
        self.assertFalse(l.shutdown_requested)
        for bad in (0, -1, True, 1.5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ApplicationLifecycle(a, c, p, start_producers=lambda: None,
                    stop_ingress=lambda: None, quiesce_producers=lambda _: True,
                    disconnect=lambda *_: None, disconnect_capacity=bad)

    # LC02
    def test_start_order(self):
        holder = {}
        def start():
            self.assertEqual(holder["c"].state, CoordinatorState.RUNNING)
            self.assertEqual(holder["p"].state, PoolState.RUNNING)
            self.assertTrue(holder["c"].is_alive)
            self.assertTrue(holder["p"].is_alive)
        l, _, c, p, _, _ = self.make(start=start)
        holder.update(c=c, p=p)
        self.assertTrue(l.start())
        self.assertTrue(l.poll())
        self.assertTrue(l.shutdown(2).clean)

    # LC03
    def test_shutdown_before_start(self):
        l, a, c, p, trace, _ = self.make()
        report = l.shutdown(2)
        self.assertTrue(report.clean)
        self.assertTrue(a.snapshot().sealed)
        self.assertEqual(c.state, CoordinatorState.NEW)
        self.assertEqual(p.state, PoolState.STOPPED)
        self.assertEqual(trace, [])

    # LC04
    def test_idempotent_report_and_no_restart(self):
        l, _, _, _, trace, _ = self.make()
        self.assertTrue(l.start())
        report = l.shutdown(2)
        self.assertIs(report, l.shutdown(2))
        self.assertEqual(trace, ["start", "stop", "quiesce"])
        with self.assertRaises(FrozenInstanceError):
            report.state = LifecycleState.FAILED
        with self.assertRaises(RuntimeError):
            l.start()

    # LC05
    def test_invalid_timeout(self):
        l, _, _, _, _, _ = self.make()
        for invalid in (-1, True, float("nan"), float("inf"), "1"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                l.shutdown(invalid)
        self.assertEqual(l.state, LifecycleState.NEW)

    # LC06
    def test_supervisor_thread_guard(self):
        l, _, _, _, _, _ = self.make()
        errors = []
        def run():
            for fn in (l.start, l.poll, l.shutdown):
                try:
                    fn()
                except RuntimeError:
                    errors.append(True)
        t = threading.Thread(target=run)
        t.start(); t.join(2)
        self.assertFalse(t.is_alive())
        self.assertEqual(errors, [True] * 3)
        self.assertEqual(l.state, LifecycleState.NEW)

    # LC07
    def test_cross_thread_shutdown_signal(self):
        l, _, _, _, _, _ = self.make()
        self.assertTrue(l.start())
        t = threading.Thread(target=l.request_shutdown)
        t.start(); t.join(2)
        self.assertFalse(l.poll())
        self.assertTrue(l.shutdown(2).clean)

    # LC08
    def test_run_until_shutdown(self):
        l, _, _, _, _, _ = self.make()
        self.assertTrue(l.start())
        l.request_shutdown()
        self.assertTrue(l.run_until_shutdown(timeout=2).clean)

    # LC09
    def test_fifo_shutdown_barrier(self):
        l, a, _, _, _, handled = self.make()
        self.assertTrue(l.start())
        a.admit(command("q1")); a.admit(command("q2"))
        report = l.shutdown(2)
        self.assertTrue(report.clean)
        self.assertEqual([e.sequence for e in handled], [1, 2, 3])
        self.assertIs(handled[-1].event_type, EventType.SHUTDOWN)
        self.assertEqual(report.shutdown_sequence, 3)
        self.assertEqual(a.admit(command()).status, AdmissionStatus.SEALED)

    # LC10
    def test_stop_normal_before_external_stop(self):
        holder = {}
        def stop():
            a = holder["a"]
            self.assertEqual(a.admit(command()).status, AdmissionStatus.NORMAL_STOPPED)
            self.assertTrue(a.admit(disconnected()).accepted)
        l, a, _, _, _, handled = self.make(stop=stop)
        holder["a"] = a
        self.assertTrue(l.start())
        self.assertTrue(l.shutdown(2).clean)
        self.assertEqual([e.event_type for e in handled], [EventType.DISCONNECT, EventType.SHUTDOWN])

    # LC11
    def test_job_submitted_by_accepted_command_before_barrier(self):
        holder = {}
        completions = []
        def handle(_event):
            self.assertTrue(holder["p"].submit(JobDraft(operation="read", data={"v": 1})).accepted)
        def complete(event):
            completions.append(event.payload.copy_data())
        def quiesce(_remaining):
            self.assertEqual(completions, [{"v": 1}])
            self.assertFalse(holder["a"].snapshot().sealed)
            return True
        l, a, _, p, _, _ = self.make(handlers={EventType.COMMAND: handle,
            EventType.WORKER_COMPLETED: complete}, quiesce=quiesce)
        holder.update(p=p, a=a)
        self.assertTrue(l.start())
        a.admit(command())
        self.assertTrue(l.shutdown(2).clean)
        self.assertEqual(p.snapshot().admitted_count, 1)

    # LC12
    def test_final_external_cleanup_event_drained(self):
        holder = {}
        def quiesce(remaining):
            self.assertGreater(remaining, 0)
            self.assertTrue(holder["a"].admit(disconnected()).accepted)
            return True
        l, a, _, _, _, handled = self.make(quiesce=quiesce)
        holder["a"] = a
        self.assertTrue(l.start())
        report = l.shutdown(2)
        self.assertTrue(report.clean)
        self.assertEqual([e.event_type for e in handled], [EventType.SHUTDOWN, EventType.DISCONNECT])
        self.assertEqual(report.pending_events, 0)

    # LC13
    def test_disconnect_dedup_and_owner_execution(self):
        calls = []
        owner = threading.current_thread()
        def close(cid, reason):
            calls.append((cid, reason, threading.current_thread()))
        l, _, _, _, _, _ = self.make(disconnect=close)
        self.assertTrue(l.start())
        def submit():
            l.request_disconnect("client-1", "first")
            l.request_disconnect("client-1", "second")
        t = threading.Thread(target=submit)
        t.start(); t.join(2)
        self.assertEqual(calls, [])
        self.assertEqual(l.pending_disconnects, 1)
        self.assertTrue(l.poll())
        self.assertEqual(calls, [("client-1", "first", owner)])
        self.assertEqual(l.pending_disconnects, 0)
        self.assertTrue(l.shutdown(2).clean)

    # LC14
    def test_disconnect_capacity_and_validation(self):
        l, _, _, _, _, _ = self.make(capacity=1)
        with self.assertRaises(RuntimeError):
            l.request_disconnect("client-1", "close")
        self.assertTrue(l.start())
        with self.assertRaises(ValueError):
            l.request_disconnect("", "close")
        l.request_disconnect("client-1", "close")
        with self.assertRaises(BufferError):
            l.request_disconnect("client-2", "close")
        self.assertEqual(l.pending_disconnects, 1)
        self.assertTrue(l.poll())
        self.assertTrue(l.shutdown(2).clean)
        with self.assertRaises(RuntimeError):
            l.request_disconnect("client-3", "close")

    # LC15
    def test_disconnect_handler_failure_is_not_retried(self):
        calls = []
        def close(*args):
            calls.append(args)
            raise OSError("private details")
        l, _, _, _, _, _ = self.make(disconnect=close)
        self.assertTrue(l.start())
        l.request_disconnect("client-1", "close")
        self.assertFalse(l.poll())
        report = l.shutdown(2)
        self.assert_issue(report, "DISCONNECT", "OSError")
        self.assertEqual(len(calls), 1)
        self.assertEqual(report.pending_disconnects, 1)
        self.assertNotIn("private details", repr(report))

    # LC16
    def test_mailbox_full_from_handler_fails_coordinator(self):
        holder = {}
        def handle(_event):
            holder["l"].request_disconnect("client-1", "close")
            holder["l"].request_disconnect("client-2", "close")
        l, a, c, _, _, _ = self.make(handlers={EventType.COMMAND: handle}, capacity=1)
        holder["l"] = l
        self.assertTrue(l.start())
        a.admit(command())
        self.assertTrue(c.join(2))
        self.assertFalse(l.poll())
        self.assert_issue(l.shutdown(2), "COORDINATOR", "FAILED")

    # LC17
    def test_control_reserve_overflow_detected(self):
        a = EventAdmission(normal_capacity=1, control_reserve=1)
        entered, release = threading.Event(), threading.Event()
        def handle(_event):
            entered.set(); release.wait(3)
        l, _, _, _, _, _ = self.make(admission=a, handlers={EventType.COMMAND: handle})
        self.addCleanup(release.set)
        self.assertTrue(l.start())
        a.admit(command()); self.assertTrue(entered.wait(2))
        self.assertTrue(a.admit(disconnected("c1")).accepted)
        self.assertTrue(a.admit(disconnected("c2")).accepted)
        self.assertEqual(a.admit(disconnected("c3")).status, AdmissionStatus.CONTROL_FULL)
        self.assertFalse(l.poll())
        release.set()
        self.assert_issue(l.shutdown(2), "ADMISSION", "CONTROL_FULL")

    # LC18
    def test_coordinator_failure_preserves_backlog(self):
        def fail(_event):
            raise RuntimeError("private command")
        l, a, c, _, _, _ = self.make(handlers={EventType.COMMAND: fail})
        a.admit(command("q1")); a.admit(command("q2"))
        # The coordinator may fail during startup or immediately afterwards.
        started = l.start()
        self.assertTrue(c.join(2))
        if started:
            self.assertFalse(l.poll())
        report = l.shutdown(2)
        self.assert_issue(report, "COORDINATOR", "FAILED")
        self.assertEqual(report.pending_events, 1)
        self.assertNotIn("private command", repr(report))

    # LC19
    def test_external_start_failure_rolls_back(self):
        calls = []
        def fail():
            calls.append("start")
            raise OSError("secret")
        l, a, c, p, _, _ = self.make(start=fail,
            stop=lambda: calls.append("stop"),
            quiesce=lambda _: calls.append("quiesce") or True)
        self.assertFalse(l.start(cleanup_timeout=2))
        self.assert_issue(l.report, "STARTUP", "OSError")
        self.assertEqual(calls, ["start", "stop", "quiesce"])
        self.assertTrue(a.snapshot().sealed)
        self.assertFalse(c.is_alive or p.is_alive)

    # LC20
    def test_pool_start_failure_no_external_start(self):
        l, _, _, p, trace, _ = self.make()
        with patch.object(p, "start", side_effect=RuntimeError("failed")):
            self.assertFalse(l.start(cleanup_timeout=2))
        self.assert_issue(l.report, "STARTUP", "RuntimeError")
        self.assertEqual(trace, [])
        self.assertEqual(p.state, PoolState.STOPPED)

    # LC21
    def test_coordinator_start_failure_drains_started_pool(self):
        l, _, c, p, trace, _ = self.make()
        with patch.object(c, "start", side_effect=RuntimeError("failed")):
            self.assertFalse(l.start(cleanup_timeout=2))
        self.assert_issue(l.report, "STARTUP", "RuntimeError")
        self.assertFalse(p.is_alive)
        self.assertEqual(trace, [])

    # LC22
    def test_stop_adapter_failure_still_quiesces(self):
        calls = []
        def stop():
            raise OSError("stop error")
        l, a, c, p, _, _ = self.make(stop=stop, quiesce=lambda _: calls.append(1) or True)
        self.assertTrue(l.start())
        self.assert_issue(l.shutdown(2), "STOP_INGRESS", "OSError")
        self.assertEqual(calls, [1])
        self.assertTrue(a.snapshot().sealed)
        self.assertFalse(c.is_alive or p.is_alive)

    # LC23
    def test_quiesce_false_never_reports_success(self):
        l, _, _, _, _, _ = self.make(quiesce=lambda _: False)
        self.assertTrue(l.start())
        report = l.shutdown(2)
        self.assert_issue(report, "QUIESCE_PRODUCERS", "INCOMPLETE")
        self.assertFalse(report.producers_quiesced)

    # LC24
    def test_quiesce_exception_never_reports_success(self):
        def fail(_remaining):
            raise OSError("quiesce error")
        l, _, c, p, _, _ = self.make(quiesce=fail)
        self.assertTrue(l.start())
        self.assert_issue(l.shutdown(2), "QUIESCE_PRODUCERS", "OSError")
        self.assertFalse(c.is_alive or p.is_alive)

    # LC25
    def test_blocked_handler_shutdown_deadline(self):
        entered, release = threading.Event(), threading.Event()
        def handle(_event):
            entered.set(); release.wait(3)
        l, a, c, _, _, _ = self.make(handlers={EventType.COMMAND: handle})
        self.addCleanup(release.set)
        self.assertTrue(l.start())
        a.admit(command()); self.assertTrue(entered.wait(2))
        report = l.shutdown(0.05)
        self.assert_issue(report, "SHUTDOWN_BARRIER", "TIMEOUT")
        self.assertTrue(report.coordinator_alive)
        release.set()
        self.assertTrue(c.join(2))

    # LC26
    def test_pool_timeout_and_late_completion_is_retained(self):
        holder = {}
        entered, release = threading.Event(), threading.Event()
        def job(_job):
            entered.set(); release.wait(3); return {"v": 1}
        def handle(_event):
            self.assertTrue(holder["p"].submit(JobDraft(operation="read")).accepted)
        l, a, c, p, _, _ = self.make(operations={"read": job}, handlers={EventType.COMMAND: handle})
        holder["p"] = p
        self.addCleanup(release.set)
        self.assertTrue(l.start())
        a.admit(command()); self.assertTrue(entered.wait(2))
        report = l.shutdown(0.1)
        self.assert_issue(report, "JOIN_POOL", "TIMEOUT")
        self.assertTrue(report.workers_alive)
        self.assertTrue(a.snapshot().sealed)
        release.set()
        self.assertTrue(p.join(2)); self.assertTrue(c.join(2))
        self.assertEqual(p.state, PoolState.FAILED)
        self.assertEqual(len(p.undelivered_completions()), 1)
        self.assertEqual(p.undelivered_completions()[0].status, AdmissionStatus.SEALED)

    # LC27
    def test_pool_failure_detected_without_silent_success(self):
        holder = {}
        completed = threading.Event()
        def handle(_event):
            self.assertTrue(holder["p"].submit(JobDraft(operation="read")).accepted)
        l, a, c, p, _, _ = self.make(handlers={EventType.COMMAND: handle})
        holder["p"] = p
        original = a.admit
        def admit(draft):
            if draft.event_type is EventType.WORKER_COMPLETED:
                from server.application.event_admission import AdmissionResult
                completed.set()
                return AdmissionResult(AdmissionStatus.CONTROL_FULL)
            return original(draft)
        self.assertTrue(l.start())
        with patch.object(a, "admit", side_effect=admit):
            a.admit(command())
            self.assertTrue(completed.wait(2))
            self.assertTrue(p.join(2))
            self.assertFalse(l.poll())
            report = l.shutdown(2)
        self.assert_issue(report, "WORKER_POOL", "FAILED")
        self.assertEqual(report.undelivered_completions, 1)

    # LC28
    def test_direct_shutdown_detects_unexpected_external_seal(self):
        l, a, c, _, _, _ = self.make()
        self.assertTrue(l.start())
        a.seal()
        self.assertTrue(c.join(2))
        report = l.shutdown(2)
        self.assert_issue(report, "ADMISSION", "UNEXPECTED_SEAL")

    # LC29
    def test_late_disconnect_after_quiescence_is_failure(self):
        holder = {}
        called = []
        def cleanup(_event):
            holder["l"].request_disconnect("client-1", "late close")
        def quiesce(_remaining):
            self.assertTrue(holder["a"].admit(disconnected()).accepted)
            return True
        l, a, _, _, _, _ = self.make(handlers={EventType.DISCONNECT: cleanup},
            quiesce=quiesce, disconnect=lambda cid, reason: called.append(cid))
        holder.update(a=a, l=l)
        self.assertTrue(l.start())
        report = l.shutdown(2)
        self.assert_issue(report, "DISCONNECT", "AFTER_PRODUCER_QUIESCENCE")
        self.assertEqual(called, ["client-1"])


if __name__ == "__main__":
    unittest.main()
