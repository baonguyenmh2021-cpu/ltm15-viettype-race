"""LTM15 - N05.7 background worker pool tests. Author: Nguyen."""
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from common.commands import ClientCommand
from common.error_codes import DraftErrorCode
from common.protocol import DecodedMessage
from server.application.coordinator import ApplicationCoordinator, CoordinatorState
from server.application.event_admission import AdmissionStatus, EventAdmission
from server.application.events import EventDraft, EventType, ShutdownPayload
from server.application.command_dispatcher import CommandDispatcher, CommandOutcome, DispatchStatus
from server.application.worker_pool import (
    BackgroundWorkerPool, JobDraft, JobSubmitStatus, PoolState, WorkerJobRejected,
)

WAIT = 5.0


def job(connection_id=None, generation=0, operation="read", **data):
    return JobDraft(operation=operation, connection_id=connection_id,
                    session_generation=generation if connection_id is not None else None,
                    data=data)


def allow_owner():
    # Test-only adapter. Real composition uses coordinator.assert_owner_thread.
    return None


class TestWorkerPool(unittest.TestCase):
    def setUp(self):
        self.admission = EventAdmission()

    def pool(self, handler=None, *, handlers=None, start=True, **kwargs):
        if handlers is None:
            handlers = {"read": handler or (lambda j: j.copy_data())}
        kwargs.setdefault("assert_owner", allow_owner)
        pool = BackgroundWorkerPool(self.admission, handlers, **kwargs)
        def cleanup():
            pool.stop_accepting()
            self.assertTrue(pool.join(WAIT), "Worker pool leaked threads")
        self.addCleanup(cleanup)
        if start:
            pool.start()
        return pool

    def gate(self):
        release = threading.Event()
        entered = threading.Event()
        def handler(j):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError("Test gate timed out")
            return j.copy_data()
        return entered, release, handler

    def drain(self, pool):
        pool.stop_accepting()
        self.assertTrue(pool.join(WAIT))
        self.assertFalse(pool.is_alive)
        result = []
        while (event := self.admission.take_nowait()) is not None:
            result.append(event)
        return result

    def wait_for(self, predicate):
        deadline = time.monotonic() + WAIT
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Condition not reached before test timeout")
            time.sleep(0.005)

    # WP01 - configuration and initial state.
    def test_configuration_and_defaults(self):
        pool = self.pool(start=False)
        self.assertEqual(pool.state, PoolState.NEW)
        self.assertEqual(pool.snapshot().outstanding_count, 0)
        self.assertFalse(pool.is_alive)
        self.assertEqual(pool.registered_operations, frozenset({"read"}))
        pool.start()
        self.assertEqual(pool.snapshot().live_workers, 2)
        self.assertEqual(pool.state, PoolState.RUNNING)
        self.drain(pool)
        self.assertEqual(pool.state, PoolState.STOPPED)

    # WP02 - invalid configuration.
    def test_invalid_configuration(self):
        for kwargs in ({"worker_count": 0}, {"worker_count": True},
                       {"max_outstanding": 1}, {"per_connection_limit": 0},
                       {"max_outstanding": 3, "per_connection_limit": 4},
                       {"assert_owner": None}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                BackgroundWorkerPool(self.admission, {"read": lambda j: {}},
                                     **({"assert_owner": allow_owner} | kwargs))
        for handlers in ({}, {"bad name": lambda j: {}}, {"read": 1}):
            with self.subTest(handlers=handlers), self.assertRaises(ValueError):
                BackgroundWorkerPool(self.admission, handlers, assert_owner=allow_owner)
        with self.assertRaises(TypeError):
            BackgroundWorkerPool(None, {"read": lambda j: {}}, assert_owner=allow_owner)

    # WP03 - immutable, detached input and safe repr.
    def test_job_snapshot(self):
        original = {"nested": [{"password": "secret-example"}]}
        draft = JobDraft(operation="read", data=original)
        original["nested"][0]["password"] = "changed"
        copy = draft.copy_data()
        self.assertEqual(copy["nested"][0]["password"], "secret-example")
        copy["nested"][0]["password"] = "changed-again"
        self.assertEqual(draft.copy_data()["nested"][0]["password"], "secret-example")
        with self.assertRaises(TypeError):
            draft.data["nested"][0]["password"] = "changed"
        with self.assertRaises(FrozenInstanceError):
            draft.operation = "other"
        self.assertNotIn("secret-example", repr(draft))

    # WP04 - generation is mandatory for connection-scoped jobs.
    def test_invalid_identity_and_generation(self):
        for kwargs in ({"operation": "bad name"}, {"connection_id": ""},
                       {"connection_id": "c1"}, {"connection_id": "c1", "session_generation": True},
                       {"connection_id": "c1", "session_generation": -1},
                       {"session_generation": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                JobDraft(**({"operation": "read"} | kwargs))

    # WP05 - reject invalid data, depth and cycles.
    def test_invalid_job_data(self):
        cyclic = {}; cyclic["self"] = cyclic
        for data in ([], {"x": object()}, {1: "x"}, {"x": float("nan")},
                     {"x": "\ud800"}, cyclic):
            with self.subTest(kind=type(data)), self.assertRaises(ValueError):
                JobDraft(operation="read", data=data)

    # WP06 - no submit before start/after stop; registry frozen.
    def test_lifecycle_and_registry(self):
        handlers = {"read": lambda j: {"original": True}}
        pool = self.pool(handlers=handlers, start=False)
        self.assertEqual(pool.submit(job()).status, JobSubmitStatus.NOT_RUNNING)
        handlers["read"] = lambda j: {"changed": True}
        handlers["other"] = lambda j: {}
        pool.start()
        self.assertEqual(pool.submit(job(operation="other")).status, JobSubmitStatus.UNKNOWN_OPERATION)
        self.assertTrue(pool.submit(job()).accepted)
        events = self.drain(pool)
        self.assertEqual(events[0].payload.copy_data(), {"original": True})
        self.assertEqual(pool.submit(job()).status, JobSubmitStatus.NOT_RUNNING)
        self.assertFalse(pool.stop_accepting())
        with self.assertRaises(RuntimeError):
            pool.start()

    # WP07 - mandatory owner guard and input type.
    def test_owner_guard(self):
        owner = threading.current_thread()
        def guard():
            if threading.current_thread() is not owner:
                raise RuntimeError("not owner")
        pool = self.pool(assert_owner=guard)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with self.assertRaises(RuntimeError):
                executor.submit(pool.submit, job()).result(WAIT)
        with self.assertRaises(ValueError):
            pool.submit({})
        self.assertEqual(pool.snapshot().accepted_count, 0)
        pool2 = self.pool(assert_owner=lambda: False)
        with self.assertRaises(RuntimeError):
            pool2.submit(job())

    # WP08 - successful completion carries original identity, generation and ID.
    def test_successful_completion(self):
        pool = self.pool()
        submission = pool.submit(job("c1", 7, text="Tiếng Việt"))
        self.assertTrue(submission.accepted)
        events = self.drain(pool)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event.event_type, EventType.WORKER_COMPLETED)
        self.assertEqual(event.connection_id, "c1")
        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.payload.job_id, submission.job_id)
        self.assertEqual(event.payload.operation, "read")
        self.assertEqual(event.payload.session_generation, 7)
        self.assertTrue(event.payload.succeeded)
        self.assertEqual(event.payload.copy_data(), {"text": "Tiếng Việt"})
        self.assertEqual(pool.snapshot().admitted_count, 1)
        self.assertFalse(self.admission.snapshot().sealed)

    # WP09 - global job has no connection/generation.
    def test_global_completion(self):
        pool = self.pool()
        pool.submit(job(value=3))
        event, = self.drain(pool)
        self.assertIsNone(event.connection_id)
        self.assertIsNone(event.payload.session_generation)

    # WP10 - expected failure is an admitted ERR completion, not fatal pool.
    def test_expected_job_rejection(self):
        def handler(j):
            raise WorkerJobRejected(DraftErrorCode.INVALID_CREDENTIALS)
        pool = self.pool(handler)
        pool.submit(job("c1"))
        event, = self.drain(pool)
        self.assertFalse(event.payload.succeeded)
        self.assertIs(event.payload.error_code, DraftErrorCode.INVALID_CREDENTIALS)
        self.assertEqual(event.payload.copy_data(), {})
        self.assertEqual(pool.state, PoolState.STOPPED)
        self.assertEqual(pool.snapshot().failed_job_count, 1)

    # WP11 - unexpected handler exception sanitized; next job still runs.
    def test_unexpected_job_failure(self):
        def handler(j):
            if j.draft.data.get("fail"):
                raise RuntimeError("secret-password-in-exception")
            return {"ok": True}
        pool = self.pool(handler, worker_count=1)
        with self.assertLogs("server.application.worker_pool", level="WARNING") as logs:
            pool.submit(job(fail=True))
            pool.submit(job(fail=False))
            first, second = self.drain(pool)
        self.assertNotIn("secret-password-in-exception", " ".join(logs.output))
        self.assertIs(first.payload.error_code, DraftErrorCode.INTERNAL_ERROR)
        self.assertTrue(second.payload.succeeded)
        self.assertEqual(pool.state, PoolState.STOPPED)

    # WP12 - malformed result (dict required, JSON-compatible values).
    def test_invalid_handler_result(self):
        for result in (None, [], {"cursor": object()}, {"x": float("inf")}):
            with self.subTest(result_type=type(result)):
                pool = self.pool(lambda j, value=result: value)
                pool.submit(job())
                event, = self.drain(pool)
                self.assertIs(event.payload.error_code, DraftErrorCode.INTERNAL_ERROR)
                self.assertFalse(event.payload.succeeded)

    # WP13 - capacity includes active job, not only queued job.
    def test_total_capacity(self):
        entered, release, handler = self.gate()
        pool = self.pool(handler, worker_count=1, max_outstanding=2, per_connection_limit=1)
        self.addCleanup(release.set)
        self.assertTrue(pool.submit(job()).accepted)
        self.assertTrue(entered.wait(WAIT))
        self.assertTrue(pool.submit(job()).accepted)
        self.assertEqual(pool.submit(job()).status, JobSubmitStatus.FULL)
        self.assertEqual(pool.snapshot().active_count, 1)
        self.assertEqual(pool.snapshot().queued_count, 1)
        release.set()
        self.assertEqual(len(self.drain(pool)), 2)

    # WP14 - connection cap, different connections and global jobs independent.
    def test_per_connection_limit(self):
        entered, release, handler = self.gate()
        pool = self.pool(handler, worker_count=1, max_outstanding=4, per_connection_limit=1)
        self.addCleanup(release.set)
        self.assertTrue(pool.submit(job("c1", 1)).accepted)
        self.assertTrue(entered.wait(WAIT))
        self.assertEqual(pool.submit(job("c1", 2)).status, JobSubmitStatus.CONNECTION_FULL)
        self.assertTrue(pool.submit(job("c2")).accepted)
        self.assertTrue(pool.submit(job()).accepted)
        release.set()
        self.assertEqual(len(self.drain(pool)), 3)

    # WP15 - capacity reusable after completion; ID not reused.
    def test_capacity_reuse(self):
        pool = self.pool(worker_count=1, max_outstanding=1, per_connection_limit=1)
        first = pool.submit(job("c1"))
        self.wait_for(lambda: pool.snapshot().completed_count == 1)
        second = pool.submit(job("c1"))
        self.assertTrue(second.accepted)
        self.assertNotEqual(first.job_id, second.job_id)
        self.assertEqual((first.job_id, second.job_id), ("job-1", "job-2"))
        self.assertEqual(len(self.drain(pool)), 2)

    # WP16 - two workers execute independently, completions may be out of order.
    def test_out_of_order_completion(self):
        entered, release, slow = self.gate()
        def handler(j):
            return slow(j) if j.draft.data.get("slow") else j.copy_data()
        pool = self.pool(handler)
        self.addCleanup(release.set)
        first = pool.submit(job(slow=True))
        self.assertTrue(entered.wait(WAIT))
        second = pool.submit(job(slow=False))
        event = self.admission.take(WAIT)
        self.assertIsNotNone(event)
        self.assertEqual(event.payload.job_id, second.job_id)
        release.set()
        remaining = self.drain(pool)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].payload.job_id, first.job_id)
        self.assertEqual(remaining[0].sequence, event.sequence + 1)

    # WP17 - stop accepting drains accepted work, no seal of shared admission.
    def test_stop_and_drain(self):
        entered, release, handler = self.gate()
        pool = self.pool(handler, worker_count=1)
        self.addCleanup(release.set)
        pool.submit(job())
        self.assertTrue(entered.wait(WAIT))
        pool.submit(job())
        self.assertTrue(pool.stop_accepting())
        self.assertEqual(pool.state, PoolState.DRAINING)
        self.assertEqual(pool.submit(job()).status, JobSubmitStatus.NOT_RUNNING)
        self.assertFalse(pool.join(0))
        release.set()
        self.assertEqual(len(self.drain(pool)), 2)
        self.assertEqual(pool.state, PoolState.STOPPED)
        self.assertFalse(self.admission.snapshot().sealed)

    # WP18 - stop before startup.
    def test_stop_before_start(self):
        pool = self.pool(start=False)
        with self.assertRaises(RuntimeError):
            pool.join(0)
        self.assertTrue(pool.stop_accepting())
        self.assertTrue(pool.join(0))
        self.assertEqual(pool.state, PoolState.STOPPED)
        with self.assertRaises(RuntimeError):
            pool.start()

    # WP19 - join validation, worker cannot join itself.
    def test_join_validation_and_self_join(self):
        pool = self.pool(lambda j: {"joined": pool.join(0)})
        for timeout in (-1, True, float("inf"), "1"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                pool.join(timeout)
        pool.submit(job())
        event, = self.drain(pool)
        self.assertIs(event.payload.error_code, DraftErrorCode.INTERNAL_ERROR)

    # WP20 - partial startup failure releases already-started workers.
    def test_partial_start_failure(self):
        pool = self.pool(start=False)
        real_start = threading.Thread.start
        def start(thread):
            if thread.name == "background-worker-2":
                raise RuntimeError("synthetic start failure")
            return real_start(thread)
        with patch.object(threading.Thread, "start", start), self.assertRaises(RuntimeError):
            pool.start()
        self.assertTrue(pool.join(WAIT))
        self.assertEqual(pool.state, PoolState.FAILED)
        self.assertEqual(pool.snapshot().live_workers, 0)
        self.assertEqual(pool.snapshot().failure_type, "RuntimeError")
        self.assertEqual(pool.submit(job()).status, JobSubmitStatus.NOT_RUNNING)

    # WP21 - control reserve exhausted: no silent loss, no retry.
    def test_control_overflow(self):
        self.admission = EventAdmission(normal_capacity=1, control_reserve=1)
        control = EventDraft(event_type=EventType.SHUTDOWN, connection_id=None,
                             payload=ShutdownPayload())
        self.admission.admit(control)
        self.admission.admit(control)
        pool = self.pool()
        submission = pool.submit(job("c1", 3, value=7))
        self.assertTrue(submission.accepted)
        self.assertTrue(pool.join(WAIT))
        snapshot = pool.snapshot()
        self.assertEqual(snapshot.state, PoolState.FAILED)
        self.assertEqual(snapshot.undelivered_count, 1)
        self.assertEqual(snapshot.admitted_count, 0)
        record, = pool.undelivered_completions()
        self.assertIs(record.status, AdmissionStatus.CONTROL_FULL)
        self.assertEqual(record.draft.payload.job_id, submission.job_id)
        self.assertEqual(record.draft.payload.copy_data(), {"value": 7})
        self.assertEqual(self.admission.pending_count, 2)
        self.assertEqual(pool.submit(job()).status, JobSubmitStatus.NOT_RUNNING)
        self.assertFalse(self.admission.snapshot().accepting_normal)

    # WP22 - admission sealed too early: drain accepted jobs and preserve failures.
    def test_sealed_admission(self):
        entered, release, handler = self.gate()
        pool = self.pool(handler, worker_count=1)
        self.addCleanup(release.set)
        pool.submit(job()); self.assertTrue(entered.wait(WAIT)); pool.submit(job())
        self.admission.seal()
        release.set()
        self.assertTrue(pool.join(WAIT))
        self.assertEqual(pool.state, PoolState.FAILED)
        records = pool.undelivered_completions()
        self.assertEqual(len(records), 2)
        self.assertTrue(all(r.status is AdmissionStatus.SEALED for r in records))
        self.assertEqual(pool.snapshot().outstanding_count, 0)
        self.assertEqual(pool.snapshot().completed_count, 2)

    # WP23 - admission raises: sanitized exception, no automatic replay.
    def test_admission_exception(self):
        pool = self.pool()
        with patch.object(self.admission, "admit", side_effect=RuntimeError("secret")) as admit:
            with self.assertLogs("server.application.worker_pool", level="ERROR") as logs:
                pool.submit(job())
                self.assertTrue(pool.join(WAIT))
            admit.assert_called_once()
        record, = pool.undelivered_completions()
        self.assertIsNone(record.status)
        self.assertEqual(record.exception_type, "RuntimeError")
        self.assertNotIn("secret", " ".join(logs.output))
        self.assertEqual(pool.state, PoolState.FAILED)

    # WP24 - contention: 40 submitters compete for 16 slots (test guard only).
    def test_concurrent_capacity(self):
        entered, release, handler = self.gate()
        pool = self.pool(handler, max_outstanding=16)
        self.addCleanup(release.set)
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda i: pool.submit(job(value=i)), range(40)))
        accepted = [r.job_id for r in results if r.accepted]
        self.assertEqual(len(accepted), 16)
        self.assertEqual(len(set(accepted)), 16)
        self.assertEqual(sum(r.status is JobSubmitStatus.FULL for r in results), 24)
        self.assertEqual(pool.snapshot().outstanding_count, 16)
        release.set()
        events = self.drain(pool)
        self.assertEqual({e.payload.job_id for e in events}, set(accepted))
        self.assertEqual([e.sequence for e in events], list(range(1, 17)))

    # WP25 - real coordinator + dispatcher: deferred job does not block next command.
    def test_coordinator_dispatcher_integration(self):
        entered, release, handler = self.gate()
        results = []
        completion = threading.Event()
        handled_second = threading.Event()
        processed = []
        def on_command(event):
            dispatcher.handle_event(event)
        def on_completion(event):
            coordinator.assert_owner_thread()
            processed.append(event)
            completion.set()
        handlers = dict.fromkeys(EventType, lambda e: None)
        handlers[EventType.COMMAND] = on_command
        handlers[EventType.WORKER_COMPLETED] = on_completion
        coordinator = ApplicationCoordinator(self.admission, handlers)
        def cleanup_coordinator():
            self.admission.seal()
            if coordinator.state is not CoordinatorState.NEW:
                self.assertTrue(coordinator.join(WAIT))
        self.addCleanup(cleanup_coordinator)
        pool = self.pool(handler, assert_owner=coordinator.assert_owner_thread)
        self.addCleanup(release.set)
        def service(ctx):
            if ctx.request_id == "q1":
                submitted = pool.submit(job(ctx.connection_id, 0, version="1.0"))
                if not submitted.accepted:
                    raise RuntimeError("unexpected test rejection")
                return CommandOutcome.deferred(submitted.job_id)
            return CommandOutcome.ok({"version": "1.0"})
        def sink(result):
            results.append(result)
            if result.context.request_id == "q2":
                handled_second.set()
        dispatcher = CommandDispatcher({ClientCommand.HELLO: service},
            authorize=lambda ctx: None, assert_owner=coordinator.assert_owner_thread,
            on_result=sink)
        coordinator.start()
        for request_id in ("q1", "q2"):
            self.assertTrue(self.admission.admit(EventDraft.from_command("c1", DecodedMessage(
                ClientCommand.HELLO, {"req_id": request_id, "version": "1.0"}))).accepted)
        self.assertTrue(entered.wait(WAIT))
        self.assertTrue(handled_second.wait(WAIT), "Coordinator blocked by background work")
        self.assertEqual([r.outcome.status for r in results], [DispatchStatus.DEFERRED, DispatchStatus.OK])
        self.assertFalse(completion.is_set())
        release.set()
        self.assertTrue(completion.wait(WAIT))
        pool.stop_accepting(); self.assertTrue(pool.join(WAIT))
        self.admission.seal(); self.assertTrue(coordinator.join(WAIT))
        self.assertEqual(coordinator.state, CoordinatorState.STOPPED)
        self.assertEqual(coordinator.snapshot().processed_count, 3)
        self.assertEqual(processed[0].payload.job_id, results[0].outcome.job_id)
        self.assertEqual(processed[0].sequence, 3)

    # WP26 - stale completion retains old generation; never applies itself.
    def test_generation_preserved_for_consumer(self):
        entered, release, handler = self.gate()
        pool = self.pool(handler)
        pool.submit(job("c1", 2))
        self.assertTrue(entered.wait(WAIT))
        current_generation = 3  # Represents a changed session in the caller.
        release.set()
        event, = self.drain(pool)
        self.assertEqual(event.payload.session_generation, 2)
        self.assertNotEqual(event.payload.session_generation, current_generation)
        self.assertEqual(event.connection_id, "c1")


if __name__ == "__main__":
    unittest.main()
