"""N05.6 tests: scoped publication, queue isolation, and coordinator wiring."""

import socket
import unittest
from unittest.mock import Mock, patch

from common.commands import ClientCommand, ServerMessage
from common.error_codes import DraftErrorCode
from common.protocol import DecodedMessage, ProtocolError, decode_message, encode_message
from common.constants import MAX_TCP_FRAME_BYTES, PROTOCOL_VERSION
from server.application.command_dispatcher import (
    CommandContext, CommandDispatcher, CommandOutcome, DispatchResult, route_for,
)
from server.application.coordinator import ApplicationCoordinator, CoordinatorState
from server.application.event_admission import EventAdmission
from server.application.events import CommandPayload, EventDraft, EventType
from server.application.event_publisher import (
    Audience, DeliveryStatus, EVENT_SCOPES, EventPublisher, SuppressionReason,
)
from server.network.connection import Connection, EnqueueResult
from server.network.connection_manager import AdmissionResult, ConnectionManager


class TestEventPublisher(unittest.TestCase):
    def setUp(self):
        self.manager = ConnectionManager(max_clients=8)
        self.a = self.connection()
        self.b = self.connection()
        self.c = self.connection()
        self.resolve = Mock(return_value=(self.a.connection_id, self.b.connection_id))
        self.disconnect = Mock(return_value=None)
        self.owner = Mock(return_value=None)
        self.publisher = self.make_publisher()

    def connection(self, capacity=4):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(sock.close)
        conn = Connection(sock, ("127.0.0.1", 12345), queue_capacity=capacity)
        self.addCleanup(conn.close)
        self.assertIs(self.manager.register(conn), AdmissionResult.ACCEPTED)
        return conn

    def make_publisher(self, **kwargs):
        options = dict(resolve_audience=self.resolve, request_disconnect=self.disconnect,
                       assert_owner=self.owner)
        options.update(kwargs)
        return EventPublisher(self.manager, **options)

    def result(self, outcome, command=ClientCommand.HELLO, body=None, connection=None):
        if body is None:
            body = {"req_id": "q1", "version": PROTOCOL_VERSION}
        context = CommandContext(1, 100, (connection or self.a).connection_id,
                                 CommandPayload(command, body), route_for(command))
        return DispatchResult(context, outcome)

    def pop(self, conn):
        raw = conn.send_queue.get_nowait()
        conn.send_queue.task_done()
        self.assertTrue(raw.endswith(b"\n"))
        return decode_message(raw[:-1], from_client=False)

    def assert_empty(self, *connections):
        for conn in connections:
            self.assertTrue(conn.send_queue.empty(), conn.connection_id)

    def room(self, **extra):
        return self.publisher.publish_room("room-1", ServerMessage.ROOM_UPDATE,
                                           {"room_id": "room-1", **extra})

    def ping(self, conn=None):
        return self.publisher.publish_unicast((conn or self.a).connection_id,
                                              ServerMessage.PING, {"ping_id": "p1"})

    def test_01_scope_coverage(self):
        expected = {
            Audience.UNICAST: "PING SESSION_ENDED PRIVATE_MESSAGE SAVE_STATUS PRACTICE_TEXT PRACTICE_COUNTDOWN PRACTICE_GO PRACTICE_TIMEOUT",
            Audience.ROOM: "ROOM_UPDATE MEMBER_EVENT CHAT_MESSAGE",
            Audience.RACE: "TEXT COUNTDOWN GO RACE RESULT RACE_CANCELLED",
            Audience.PARTICIPANTS: "ONLINE_UPDATE GLOBAL_MESSAGE",
            Audience.LOBBY: "ROOM_LIST_CHANGED",
            Audience.ALL_CONNECTIONS: "SERVER_SHUTDOWN",
        }
        self.assertEqual(len(EVENT_SCOPES), 21)
        self.assertEqual(dict(EVENT_SCOPES), {ServerMessage(m): a for a, names in expected.items() for m in names.split()})
        with self.assertRaises(TypeError):
            EVENT_SCOPES[ServerMessage.PING] = Audience.ROOM

    def test_02_configuration(self):
        for key, value in [("resolve_audience", None), ("request_disconnect", None),
                           ("assert_owner", None), ("allow_draft_errors", 1)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.make_publisher(**{key: value})

    def test_03_owner_guard_precedes_callbacks(self):
        self.owner.side_effect = RuntimeError("wrong thread")
        with self.assertRaises(RuntimeError):
            self.room()
        self.resolve.assert_not_called()
        self.assert_empty(self.a, self.b, self.c)

    def test_04_ok_reply_only_origin(self):
        report = self.publisher.publish_result(self.result(CommandOutcome.ok({"version": PROTOCOL_VERSION})))
        self.assertEqual(report.queued_count, 1)
        msg = self.pop(self.a)
        self.assertIs(msg.command, ServerMessage.OK)
        self.assertEqual(msg.payload, {"req_id": "q1", "cmd": "HELLO", "data": {"version": PROTOCOL_VERSION}})
        self.assert_empty(self.b, self.c)
        self.resolve.assert_not_called()

    def test_05_confirmed_err(self):
        self.publisher.publish_result(self.result(CommandOutcome.err(DraftErrorCode.INVALID_STATE)))
        msg = self.pop(self.a)
        self.assertIs(msg.command, ServerMessage.ERR)
        self.assertEqual(msg.error_code, 3)
        self.assertEqual(msg.payload, {"req_id": "q1", "cmd": "HELLO", "message": "Invalid state"})
        self.assert_empty(self.b, self.c)

    def test_06_finalized_errors_publish_by_default(self):
        cases = (
            (DraftErrorCode.FORBIDDEN, 102, "Permission denied"),
            (DraftErrorCode.INVALID_CREDENTIALS, 103, "Invalid credentials"),
            (DraftErrorCode.USERNAME_EXISTS, 104, "Username unavailable"),
            (DraftErrorCode.DATABASE_UNAVAILABLE, 501, "Database unavailable"),
        )
        for code, wire_number, message in cases:
            with self.subTest(code=code):
                result = self.result(CommandOutcome.err(code))
                self.assertEqual(self.publisher.publish_result(result).queued_count, 1)
                decoded = self.pop(self.a)
                self.assertIs(decoded.command, ServerMessage.ERR)
                self.assertEqual(decoded.error_code, wire_number)
                self.assertEqual(
                    decoded.payload,
                    {"req_id": "q1", "cmd": "HELLO", "message": message},
                )
                self.assert_empty(self.b, self.c)

    def test_07_legacy_keyword_is_accepted(self):
        publisher = self.make_publisher(allow_draft_errors=True)
        publisher.publish_result(self.result(CommandOutcome.err(DraftErrorCode.FORBIDDEN)))
        msg = self.pop(self.a)
        self.assertEqual(msg.error_code, int(DraftErrorCode.FORBIDDEN))
        self.assertEqual(msg.payload["message"], "Permission denied")

    def test_08_deferred_no_wire(self):
        report = self.publisher.publish_result(self.result(CommandOutcome.deferred("job-1")))
        self.assertIs(report.suppressed, SuppressionReason.DEFERRED)
        self.assertEqual(report.recipients, ())
        self.assert_empty(self.a, self.b, self.c)

    def test_09_one_way_success_and_rejection(self):
        for outcome in (CommandOutcome.no_reply(), CommandOutcome.err(DraftErrorCode.INVALID_STATE)):
            report = self.publisher.publish_result(self.result(outcome, ClientCommand.PONG, {"ping_id": "p1"}))
            self.assertIs(report.suppressed, SuppressionReason.ONE_WAY)
        self.assert_empty(self.a, self.b, self.c)

    def test_10_invalid_outcome_contract(self):
        with self.assertRaises(ValueError):
            self.publisher.publish_result(self.result(CommandOutcome.no_reply()))
        with self.assertRaises(ValueError):
            self.publisher.publish_result(self.result(CommandOutcome.ok({}), ClientCommand.PONG, {"ping_id": "p1"}))
        self.assert_empty(self.a, self.b, self.c)

    def test_11_unicast_private_and_save_status(self):
        for message, body in [(ServerMessage.PRIVATE_MESSAGE, {"content": "Xin chào"}),
                              (ServerMessage.SAVE_STATUS, {"race_id": "race-1", "status": "SAVED"})]:
            self.publisher.publish_unicast(self.b.connection_id, message, body)
            self.assertIs(self.pop(self.b).command, message)
        self.assert_empty(self.a, self.c)
        self.resolve.assert_not_called()

    def test_12_room_scope_deduplicates(self):
        self.resolve.return_value = (self.b.connection_id, self.a.connection_id, self.b.connection_id)
        report = self.room()
        self.resolve.assert_called_once_with(Audience.ROOM, "room-1", ServerMessage.ROOM_UPDATE)
        self.assertEqual([r.connection_id for r in report.recipients], [self.b.connection_id, self.a.connection_id])
        self.assertEqual(report.queued_count, 2)
        self.assertEqual(self.pop(self.a).payload["room_id"], "room-1")
        self.pop(self.b)
        self.assert_empty(self.a, self.b, self.c)

    def test_13_race_audience_differs_from_room(self):
        self.resolve.side_effect = lambda audience, resource, msg: ((self.a.connection_id, self.c.connection_id)
                    if audience is Audience.RACE else (self.a.connection_id, self.b.connection_id))
        self.publisher.publish_race("race-1", ServerMessage.GO, {"race_id": "race-1", "time_limit": 180})
        self.resolve.assert_called_once_with(Audience.RACE, "race-1", ServerMessage.GO)
        self.assertIs(self.pop(self.a).command, ServerMessage.GO)
        self.assertIs(self.pop(self.c).command, ServerMessage.GO)
        self.assert_empty(self.b)

    def test_14_result_specific_entitlement(self):
        self.resolve.side_effect = lambda audience, resource, msg: ((self.a.connection_id, self.c.connection_id)
                 if msg is ServerMessage.RESULT else (self.a.connection_id,))
        self.publisher.publish_race("race-1", ServerMessage.RACE, {"race_id": "race-1", "players": []})
        self.publisher.publish_race("race-1", ServerMessage.RESULT, {"race_id": "race-1", "results": []})
        self.assertIs(self.pop(self.a).command, ServerMessage.RACE)
        self.assertIs(self.pop(self.a).command, ServerMessage.RESULT)
        self.assertIs(self.pop(self.c).command, ServerMessage.RESULT)
        self.assert_empty(self.b, self.c)

    def test_15_global_filtered_audiences(self):
        self.resolve.side_effect = lambda audience, resource, msg: ((self.a.connection_id, self.b.connection_id)
                 if audience is Audience.PARTICIPANTS else (self.b.connection_id,))
        self.publisher.publish_global(ServerMessage.ONLINE_UPDATE, {"users": []})
        self.publisher.publish_global(ServerMessage.GLOBAL_MESSAGE, {"content": "Xin chào"})
        self.publisher.publish_global(ServerMessage.ROOM_LIST_CHANGED, {"reason": "CREATED"})
        self.assertIs(self.pop(self.a).command, ServerMessage.ONLINE_UPDATE)
        self.assertIs(self.pop(self.b).command, ServerMessage.ONLINE_UPDATE)
        self.assertIs(self.pop(self.a).command, ServerMessage.GLOBAL_MESSAGE)
        self.assertIs(self.pop(self.b).command, ServerMessage.GLOBAL_MESSAGE)
        self.assertIs(self.pop(self.b).command, ServerMessage.ROOM_LIST_CHANGED)
        self.assert_empty(self.a, self.c)
        self.assertEqual(
            [call.args[0] for call in self.resolve.call_args_list],
            [Audience.PARTICIPANTS, Audience.PARTICIPANTS, Audience.LOBBY],
        )

    def test_16_shutdown_all_connections(self):
        report = self.publisher.publish_global(ServerMessage.SERVER_SHUTDOWN, {"reason": "OPERATOR"})
        self.assertEqual(report.queued_count, 3)
        for conn in (self.a, self.b, self.c):
            self.assertIs(self.pop(conn).command, ServerMessage.SERVER_SHUTDOWN)
        self.resolve.assert_not_called()

    def test_17_reject_wrong_scope(self):
        operations = [lambda: self.publisher.publish_global(ServerMessage.PRIVATE_MESSAGE, {}),
                      lambda: self.publisher.publish_room("room-1", ServerMessage.RESULT, {"race_id": "race-1"}),
                      lambda: self.publisher.publish_unicast(self.a.connection_id, ServerMessage.OK, {}),
                      lambda: self.publisher.publish_race("race-1", ServerMessage.ROOM_UPDATE, {}),
                      lambda: self.publisher.publish_global("SERVER_SHUTDOWN", {})]
        for operation in operations:
            with self.assertRaises(ValueError):
                operation()
        self.resolve.assert_not_called()
        self.assert_empty(self.a, self.b, self.c)

    def test_18_resource_id_and_req_id_validation(self):
        for payload in ({}, {"room_id": "other"}, {"room_id": "room-1", "req_id": "q1"}):
            with self.assertRaises(ValueError):
                self.publisher.publish_room("room-1", ServerMessage.ROOM_UPDATE, payload)
        with self.assertRaises(ValueError):
            self.publisher.publish_race("race-1", ServerMessage.GO, {"race_id": "race-2"})
        with self.assertRaises(ValueError):
            self.publisher.publish_unicast("bad id", ServerMessage.PING, {})
        self.assert_empty(self.a, self.b, self.c)

    def test_19_invalid_recipient_snapshot_no_partial_enqueue(self):
        for bad in [(self.a.connection_id, "bad id"), [self.a.connection_id], (self.a.connection_id,) * 9]:
            self.resolve.return_value = bad
            with self.assertRaises(ValueError):
                self.room()
            self.assert_empty(self.a, self.b, self.c)

    def test_20_missing_closed_and_empty_audience(self):
        self.b.close()
        self.resolve.return_value = ("missing-connection", self.b.connection_id, self.a.connection_id)
        report = self.room()
        self.assertEqual([r.status for r in report.recipients], [DeliveryStatus.MISSING, DeliveryStatus.CLOSED, DeliveryStatus.QUEUED])
        self.assertEqual(report.failed_count, 2)
        self.resolve.return_value = ()
        self.assertEqual(self.room().recipients, ())
        self.disconnect.assert_not_called()

    def test_21_queue_full_quarantines_only_slow_client(self):
        for _ in range(4):
            self.assertIs(self.a.enqueue(b"preexisting\n"), EnqueueResult.ACCEPTED)
        report = self.room()
        self.assertEqual([r.status for r in report.recipients], [DeliveryStatus.FULL, DeliveryStatus.QUEUED])
        self.disconnect.assert_called_once_with(self.a.connection_id, "Send queue full")
        self.assertFalse(self.a.is_closed, "Publisher must not perform socket close")
        self.a.send_queue.get_nowait()
        self.a.send_queue.task_done()
        report = self.room()
        self.assertEqual([r.status for r in report.recipients], [DeliveryStatus.QUARANTINED, DeliveryStatus.QUEUED])
        self.disconnect.assert_called_once()
        self.assertEqual(self.a.send_queue.qsize(), 3)
        self.assertEqual(self.b.send_queue.qsize(), 2)
        self.assert_empty(self.c)

    def test_22_new_connection_not_quarantined(self):
        for _ in range(4):
            self.a.enqueue(b"old\n")
        self.assertIs(self.ping().recipients[0].status, DeliveryStatus.FULL)
        self.a.close()
        self.manager.remove(self.a.connection_id)
        replacement = self.connection()
        self.assertEqual(self.ping(replacement).queued_count, 1)
        self.assertIs(self.pop(replacement).command, ServerMessage.PING)

    def test_23_enqueue_close_race(self):
        with patch.object(self.a, "enqueue", return_value=EnqueueResult.CLOSED):
            report = self.ping()
        self.assertIs(report.recipients[0].status, DeliveryStatus.CLOSED)
        self.disconnect.assert_not_called()

    def test_24_disconnect_request_failure_propagates(self):
        for _ in range(4):
            self.a.enqueue(b"old\n")
        self.disconnect.side_effect = RuntimeError("lifecycle request failed")
        with self.assertRaises(RuntimeError):
            self.ping()
        self.assertIs(self.ping().recipients[0].status, DeliveryStatus.QUARANTINED)
        self.disconnect.assert_called_once()

    def test_29_invalid_disconnect_callback_result(self):
        for _ in range(4):
            self.a.enqueue(b"old\n")
        self.disconnect.return_value = False
        with self.assertRaises(RuntimeError):
            self.ping()
        self.assertIs(self.ping().recipients[0].status, DeliveryStatus.QUARANTINED)

    def test_25_causal_fifo_and_encode_once(self):
        with patch("server.application.event_publisher.encode_message", wraps=encode_message) as encoder:
            for msg in (ServerMessage.TEXT, ServerMessage.GO, ServerMessage.RACE, ServerMessage.RESULT):
                self.publisher.publish_race("race-1", msg, {"race_id": "race-1"})
            self.assertEqual(encoder.call_count, 4)
        expected = [ServerMessage.TEXT, ServerMessage.GO, ServerMessage.RACE, ServerMessage.RESULT]
        for conn in (self.a, self.b):
            self.assertEqual([self.pop(conn).command for _ in range(4)], expected)
        self.assert_empty(self.c)

    def test_26_oversized_frame_no_partial_publish(self):
        with self.assertRaises(ProtocolError):
            self.room(content="x" * (MAX_TCP_FRAME_BYTES + 1))
        self.assert_empty(self.a, self.b, self.c)
        self.resolve.assert_not_called()

    def test_27_invalid_json_no_partial_publish(self):
        with self.assertRaises(ProtocolError):
            self.room(value=object())
        self.assert_empty(self.a, self.b, self.c)

    def test_28_dispatcher_coordinator_pipeline(self):
        admission = EventAdmission()
        holder = {}
        owner = lambda: holder["coordinator"].assert_owner_thread()
        publisher = self.make_publisher(assert_owner=owner)
        dispatcher = CommandDispatcher({ClientCommand.HELLO: lambda ctx: CommandOutcome.ok({"version": PROTOCOL_VERSION})},
                    authorize=lambda ctx: None, assert_owner=owner, on_result=publisher.handle_result)
        handlers = dict.fromkeys(EventType, lambda event: None)
        handlers[EventType.COMMAND] = dispatcher.handle_event
        coordinator = ApplicationCoordinator(admission, handlers)
        holder["coordinator"] = coordinator
        def cleanup():
            admission.seal()
            if coordinator.state is not CoordinatorState.NEW:
                self.assertTrue(coordinator.join(5))
        self.addCleanup(cleanup)
        for i in range(3):
            draft = EventDraft.from_command(self.a.connection_id, DecodedMessage(ClientCommand.HELLO,
                                               {"req_id": f"q{i}", "version": PROTOCOL_VERSION}))
            self.assertTrue(admission.admit(draft).accepted)
        coordinator.start()
        admission.seal()
        self.assertTrue(coordinator.join(5))
        self.assertIs(coordinator.state, CoordinatorState.STOPPED)
        self.assertEqual(coordinator.snapshot().processed_count, 3)
        self.assertEqual([self.pop(self.a).payload["req_id"] for _ in range(3)], ["q0", "q1", "q2"])
        self.assert_empty(self.b, self.c)


if __name__ == "__main__":
    unittest.main()
