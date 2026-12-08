"""LTM15 - VietType Race: N05.4 dispatcher contract and component tests.
Author: Nguyen

No business services or sockets are required. Authorization stubs are local
only; production must inject the real N05.5 policy. The final tests use the
actual event admission and coordinator with real threads.
"""
import threading
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import Mock

from common.commands import ClientCommand
from common.error_codes import DraftErrorCode
from common.protocol import DecodedMessage
from server.application.command_dispatcher import (
    COMMAND_ROUTES, CommandContext, CommandDispatcher, CommandOutcome,
    CommandRejected, DispatchContractError, DispatchStatus, ServiceRoute,
    route_for,
)
from server.application.coordinator import ApplicationCoordinator, CoordinatorState, FailureStage
from server.application.event_admission import EventAdmission
from server.application.events import (
    ApplicationEvent, EventDraft, EventType, ShutdownPayload,
)


C = ClientCommand
E = DraftErrorCode
S = DispatchStatus


def draft(command=C.HELLO, payload=None, connection_id="client-1"):
    if payload is None:
        payload = {"req_id": "q1", "version": "1.0"}
    return EventDraft.from_command(connection_id, DecodedMessage(command, payload))


def event(command=C.HELLO, payload=None, sequence=1, received_at_ns=100):
    return ApplicationEvent.from_draft(draft(command, payload), sequence=sequence,
                                       received_at_ns=received_at_ns)


def allow(_context):
    """Test fixture only, not a production permission policy."""


def owner_stub():
    """Isolated dispatcher test fixture only."""


class TestCommandDispatcher(unittest.TestCase):
    def make_dispatcher(self, handlers=None, *, authorize=allow,
                        owner=owner_stub, sink=None):
        return CommandDispatcher({} if handlers is None else handlers,
                                 authorize=authorize, assert_owner=owner,
                                 on_result=(lambda _result: None) if sink is None else sink)

    def test_route_coverage(self):  # CD01
        self.assertEqual(len(COMMAND_ROUTES), 43)
        self.assertEqual(set(COMMAND_ROUTES), set(C))
        self.assertEqual(set(COMMAND_ROUTES.values()), set(ServiceRoute))
        self.assertTrue(all(type(key) is C for key in COMMAND_ROUTES))

    def test_explicit_routes(self):  # CD02
        expected = {
            ServiceRoute.SESSION: "HELLO QUIT PONG",
            ServiceRoute.AUTH: "REGISTER LOGIN GUEST LOGOUT",
            ServiceRoute.PLAYER: "GET_PROFILE UPDATE_PROFILE CHANGE_PASSWORD",
            ServiceRoute.LOBBY: "LIST_ONLINE LIST_ROOMS",
            ServiceRoute.ROOM: "CREATE JOIN LEAVE GET_ROOM SET_DIFFICULTY READY UNREADY REPLAY",
            ServiceRoute.RACE: "FINISH GET_RESULT",
            ServiceRoute.PROGRESS: "PROGRESS",
            ServiceRoute.CHAT: "CHAT_ROOM CHAT_PRIVATE CHAT_GLOBAL",
            ServiceRoute.RANKING: "GET_HISTORY GET_RACE_DETAIL GET_RECORDS GET_LEADERBOARD GET_PERFORMANCE",
            ServiceRoute.TEXT_ADMIN: "LIST_TEXTS GET_TEXT ADD_TEXT UPDATE_TEXT SET_TEXT_STATUS",
            ServiceRoute.STATISTICS: "GET_STATS",
            ServiceRoute.ACCOUNT_ADMIN: "LIST_ACCOUNTS SET_ACCOUNT_STATUS",
            ServiceRoute.PRACTICE: "PRACTICE_START PRACTICE_FINISH PRACTICE_CANCEL GET_PRACTICE_HISTORY",
        }
        for route, names in expected.items():
            for name in names.split():
                with self.subTest(command=name):
                    self.assertIs(route_for(C(name)), route)

    def test_route_table_immutable_and_strict_enum(self):  # CD03
        with self.assertRaises(TypeError):
            COMMAND_ROUTES[C.HELLO] = ServiceRoute.ROOM
        for invalid in ("HELLO", None, 42):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                route_for(invalid)

    def test_registry_configuration(self):  # CD04
        for handlers in ({"HELLO": lambda c: CommandOutcome.ok({})}, {C.HELLO: None}):
            with self.subTest(handlers=handlers), self.assertRaises(ValueError):
                self.make_dispatcher(handlers)
        with self.assertRaises(TypeError):
            self.make_dispatcher([])
        for bad in ("authorize", "assert_owner", "on_result"):
            callbacks = dict(authorize=allow, assert_owner=owner_stub, on_result=lambda r: None)
            callbacks[bad] = None
            with self.subTest(callback=bad), self.assertRaises(ValueError):
                CommandDispatcher({}, **callbacks)

    def test_registry_is_copied(self):  # CD05
        handler = Mock(return_value=CommandOutcome.ok({"version": "1.0"}))
        registry = {C.HELLO: handler}
        dispatcher = self.make_dispatcher(registry)
        registry.clear()
        self.assertEqual(dispatcher.registered_commands, frozenset({C.HELLO}))
        self.assertIs(dispatcher.dispatch(event()).outcome.status, S.OK)
        handler.assert_called_once()

    def test_context_and_ok(self):  # CD06
        handler = Mock(return_value=CommandOutcome.ok({"version": "1.0"}))
        dispatcher = self.make_dispatcher({C.HELLO: handler})
        result = dispatcher.dispatch(event(sequence=7, received_at_ns=999))
        context = result.context
        self.assertIsInstance(context, CommandContext)
        self.assertEqual((context.sequence, context.received_at_ns), (7, 999))
        self.assertEqual(context.connection_id, "client-1")
        self.assertIs(context.command, C.HELLO)
        self.assertIs(context.route, ServiceRoute.SESSION)
        self.assertEqual(context.request_id, "q1")
        self.assertTrue(context.expects_reply)
        self.assertTrue(result.should_reply)
        self.assertEqual(result.outcome.copy_data(), {"version": "1.0"})
        handler.assert_called_once_with(context)
        with self.assertRaises(FrozenInstanceError):
            context.sequence = 99

    def test_owner_authorization_handler_sink_order(self):  # CD07
        calls = []
        def handler(context):
            calls.append("handler")
            return CommandOutcome.ok({})
        dispatcher = self.make_dispatcher({C.HELLO: handler},
                                          authorize=lambda c: calls.append("authorize"),
                                          owner=lambda: calls.append("owner"),
                                          sink=lambda r: calls.append("sink"))
        self.assertIsNone(dispatcher.handle_event(event()))
        self.assertEqual(calls, ["owner", "authorize", "handler", "sink"])

    def test_owner_rejection_has_no_side_effect(self):  # CD08
        authorize, handler, sink = Mock(), Mock(), Mock()
        def wrong_owner():
            raise RuntimeError("wrong thread")
        dispatcher = self.make_dispatcher({C.HELLO: handler}, authorize=authorize,
                                          owner=wrong_owner, sink=sink)
        with self.assertRaises(RuntimeError):
            dispatcher.handle_event(event())
        authorize.assert_not_called()
        handler.assert_not_called()
        sink.assert_not_called()

    def test_non_command_and_unstamped_rejected(self):  # CD09
        authorize = Mock()
        dispatcher = self.make_dispatcher(authorize=authorize)
        shutdown = ApplicationEvent.from_draft(
            EventDraft(event_type=EventType.SHUTDOWN, connection_id=None,
                       payload=ShutdownPayload()), sequence=1, received_at_ns=100)
        for bad in (None, draft(), shutdown):
            with self.subTest(value=bad), self.assertRaises(DispatchContractError):
                dispatcher.dispatch(bad)
        authorize.assert_not_called()

    def test_authorization_denial(self):  # CD10
        handler = Mock()
        authorize = Mock(side_effect=CommandRejected(E.FORBIDDEN))
        result = self.make_dispatcher({C.HELLO: handler}, authorize=authorize).dispatch(event())
        self.assertIs(result.outcome.status, S.ERR)
        self.assertIs(result.outcome.error_code, E.FORBIDDEN)
        self.assertTrue(result.should_reply)
        handler.assert_not_called()
        authorize.assert_called_once_with(result.context)

    def test_missing_handler_after_authorization(self):  # CD11
        auth = Mock(return_value=None)
        result = self.make_dispatcher(authorize=auth).dispatch(event())
        auth.assert_called_once_with(result.context)
        self.assertIs(result.outcome.error_code, E.FEATURE_DISABLED)
        self.assertTrue(result.should_reply)
        result = self.make_dispatcher(authorize=Mock(side_effect=CommandRejected(E.FORBIDDEN))).dispatch(event())
        self.assertIs(result.outcome.error_code, E.FORBIDDEN)

    def test_false_or_true_policy_return_never_allows(self):  # CD12
        for value in (False, True, "allow"):
            handler = Mock()
            dispatcher = self.make_dispatcher({C.HELLO: handler}, authorize=lambda c: value)
            with self.subTest(value=value), self.assertRaises(DispatchContractError):
                dispatcher.dispatch(event())
            handler.assert_not_called()

    def test_expected_business_rejection(self):  # CD13
        handler = Mock(side_effect=CommandRejected(E.ROOM_FULL))
        result = self.make_dispatcher({C.READY: handler}).dispatch(
            event(C.READY, {"req_id": "q2", "room_id": "room-1"}))
        self.assertIs(result.outcome.status, S.ERR)
        self.assertIs(result.outcome.error_code, E.ROOM_FULL)
        self.assertEqual(result.context.request_id, "q2")
        self.assertTrue(result.should_reply)
        handler.assert_called_once()

    def test_handler_returned_error(self):  # CD14
        result = self.make_dispatcher({C.HELLO: lambda c: CommandOutcome.err(E.INVALID_STATE)}).dispatch(event())
        self.assertIs(result.outcome.error_code, E.INVALID_STATE)
        self.assertTrue(result.should_reply)

    def test_unexpected_error_propagates(self):  # CD15
        error = RuntimeError("unexpected service failure")
        handler, sink = Mock(side_effect=error), Mock()
        dispatcher = self.make_dispatcher({C.HELLO: handler}, sink=sink)
        with self.assertRaises(RuntimeError) as caught:
            dispatcher.handle_event(event())
        self.assertIs(caught.exception, error)
        handler.assert_called_once()
        sink.assert_not_called()
        bad_policy = self.make_dispatcher({C.HELLO: handler}, authorize=Mock(side_effect=error))
        with self.assertRaises(RuntimeError):
            bad_policy.dispatch(event())
        self.assertEqual(handler.call_count, 1)

    def test_deferred_request(self):  # CD16
        result = self.make_dispatcher({C.HELLO: lambda c: CommandOutcome.deferred("job-1")}).dispatch(event())
        self.assertIs(result.outcome.status, S.DEFERRED)
        self.assertEqual(result.outcome.job_id, "job-1")
        self.assertEqual(result.context.request_id, "q1")
        self.assertFalse(result.should_reply)
        self.assertIsNone(result.outcome.copy_data())

    def test_one_way_success(self):  # CD17
        for command, payload in ((C.PONG, {"ping_id": "ping-1"}),
                                 (C.PROGRESS, {"race_id": "race-1", "correct_chars": 10})):
            handler = Mock(return_value=CommandOutcome.no_reply())
            result = self.make_dispatcher({command: handler}).dispatch(event(command, payload))
            with self.subTest(command=command):
                self.assertIs(result.outcome.status, S.NO_REPLY)
                self.assertIsNone(result.context.request_id)
                self.assertFalse(result.should_reply)
                handler.assert_called_once_with(result.context)

    def test_one_way_rejection_no_correlated_reply(self):  # CD18
        pong = event(C.PONG, {"ping_id": "ping-1"})
        for dispatcher in (self.make_dispatcher(),
                           self.make_dispatcher(authorize=Mock(side_effect=CommandRejected(E.INVALID_STATE))),
                           self.make_dispatcher({C.PONG: lambda c: CommandOutcome.err(E.INVALID_STATE)})):
            result = dispatcher.dispatch(pong)
            self.assertIs(result.outcome.status, S.ERR)
            self.assertFalse(result.should_reply)

    def test_wrong_outcome_classification(self):  # CD19
        cases = ((event(), None), (event(), {}), (event(), CommandOutcome.no_reply()),
                 (event(C.PONG, {"ping_id": "p1"}), CommandOutcome.ok({})),
                 (event(C.PONG, {"ping_id": "p1"}), CommandOutcome.deferred("job-1")))
        for command_event, outcome in cases:
            dispatcher = self.make_dispatcher({command_event.payload.command: lambda c: outcome})
            with self.subTest(outcome=outcome), self.assertRaises(DispatchContractError):
                dispatcher.dispatch(command_event)

    def test_outcome_schema(self):  # CD20
        bad = (lambda: CommandOutcome("OK", data={}), lambda: CommandOutcome.ok([]),
               lambda: CommandOutcome(S.OK, {}, E.INVALID_STATE), lambda: CommandOutcome.err(3),
               lambda: CommandOutcome(S.ERR), lambda: CommandOutcome.deferred("bad id"),
               lambda: CommandOutcome(S.NO_REPLY, data={}), lambda: CommandRejected(3))
        for factory in bad:
            with self.subTest(factory=factory), self.assertRaises(ValueError):
                factory()

    def test_nested_outcome_snapshot_and_repr(self):  # CD21
        source = {"nested": [{"secret": "hidden-value"}]}
        outcome = CommandOutcome.ok(source)
        source["nested"][0]["secret"] = "changed"
        self.assertEqual(outcome.copy_data(), {"nested": [{"secret": "hidden-value"}]})
        with self.assertRaises(TypeError):
            outcome.data["nested"][0]["secret"] = "changed"
        detached = outcome.copy_data()
        detached["nested"].clear()
        self.assertEqual(len(outcome.data["nested"]), 1)
        self.assertNotIn("hidden-value", repr(outcome))
        with self.assertRaises(FrozenInstanceError):
            outcome.status = S.ERR

    def test_invalid_result_json(self):  # CD22
        cycle = []
        cycle.append(cycle)
        for data in ({1: "bad"}, {"value": object()}, {"n": float("nan")},
                     {"n": float("inf")}, {"text": "\ud800"}, {"cycle": cycle}):
            with self.subTest(kind=type(next(iter(data.values()))).__name__), self.assertRaises(ValueError):
                CommandOutcome.ok(data)

    def test_result_sink_all_statuses_exactly_once(self):  # CD23
        cases = ((event(), CommandOutcome.ok({})), (event(), CommandOutcome.err(E.INVALID_STATE)),
                 (event(), CommandOutcome.deferred("job-1")),
                 (event(C.PONG, {"ping_id": "p1"}), CommandOutcome.no_reply()))
        for command_event, outcome in cases:
            sink = Mock()
            dispatcher = self.make_dispatcher({command_event.payload.command: lambda c: outcome}, sink=sink)
            dispatcher.handle_event(command_event)
            sink.assert_called_once()
            self.assertIs(sink.call_args.args[0].outcome, outcome)
        sink = Mock(side_effect=RuntimeError("sink failed"))
        handler = Mock(return_value=CommandOutcome.ok({}))
        with self.assertRaises(RuntimeError):
            self.make_dispatcher({C.HELLO: handler}, sink=sink).handle_event(event())
        handler.assert_called_once()
        sink.assert_called_once()


class TestDispatcherCoordinator(unittest.TestCase):
    def setup_runtime(self, handler):
        admission = EventAdmission()
        results = []
        dispatcher = CommandDispatcher({C.HELLO: handler}, authorize=allow,
                                       assert_owner=lambda: coordinator.assert_owner_thread(),
                                       on_result=results.append)
        handlers = dict.fromkeys(EventType, lambda _event: None)
        handlers[EventType.COMMAND] = dispatcher.handle_event
        coordinator = ApplicationCoordinator(admission, handlers)
        def cleanup():
            admission.seal()
            if coordinator.state is not CoordinatorState.NEW:
                self.assertTrue(coordinator.join(5), "Coordinator did not terminate")
        self.addCleanup(cleanup)
        return admission, coordinator, dispatcher, results

    def test_coordinator_dispatches_in_order_and_survives_rejection(self):  # CD24
        threads = []
        def handler(context):
            threads.append(threading.current_thread())
            if context.request_id == "q2":
                raise CommandRejected(E.INVALID_STATE)
            return CommandOutcome.ok({"sequence": context.sequence})
        admission, coordinator, dispatcher, results = self.setup_runtime(handler)
        for i in range(1, 4):
            self.assertTrue(admission.admit(draft(payload={"req_id": f"q{i}", "version": "1.0"})).accepted)
        with self.assertRaises(RuntimeError):
            dispatcher.dispatch(event())
        coordinator.start()
        admission.seal()
        self.assertTrue(coordinator.join(5))
        self.assertIs(coordinator.state, CoordinatorState.STOPPED)
        self.assertEqual([r.context.sequence for r in results], [1, 2, 3])
        self.assertEqual([r.outcome.status for r in results], [S.OK, S.ERR, S.OK])
        self.assertEqual(len(set(threads)), 1)
        self.assertEqual(threads[0].name, "application-coordinator")
        self.assertEqual(coordinator.snapshot().processed_count, 3)
        self.assertEqual(admission.pending_count, 0)

    def test_fatal_handler_failure_preserves_backlog(self):  # CD25
        def handler(context):
            if context.request_id == "q2":
                raise RuntimeError("unexpected failure")
            return CommandOutcome.ok({})
        admission, coordinator, _, results = self.setup_runtime(handler)
        for i in range(1, 4):
            self.assertTrue(admission.admit(draft(payload={"req_id": f"q{i}", "version": "1.0"})).accepted)
        coordinator.start()
        self.assertTrue(coordinator.join(5))
        snapshot = coordinator.snapshot()
        self.assertIs(snapshot.state, CoordinatorState.FAILED)
        self.assertIs(snapshot.failure.stage, FailureStage.HANDLER)
        self.assertEqual(snapshot.failure.sequence, 2)
        self.assertEqual(snapshot.processed_count, 1)
        self.assertEqual([r.context.request_id for r in results], ["q1"])
        self.assertTrue(admission.snapshot().sealed)
        self.assertEqual(admission.pending_count, 1)


if __name__ == "__main__":
    unittest.main()
