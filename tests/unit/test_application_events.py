"""LTM15 - VietType Race: N05.1 application event model tests.

Run at repository root:
    python -m unittest tests.unit.test_application_events -v
No server, database, threads, or wall-clock timing required.
"""

import unittest
from dataclasses import FrozenInstanceError

from common.commands import ClientCommand, ServerMessage, DiscoveryMessage
from common.error_codes import DraftErrorCode
from common.protocol import DecodedMessage, ProtocolError
from common.validators import ValidationError
from server.application.events import (
    ApplicationEvent, CommandPayload, CompletionPayload, ConnectedPayload,
    DisconnectPayload, EventDraft, EventType, ProtocolViolationPayload,
    ShutdownPayload, TimerPayload,
)

CID = "connection-1"


def hello():
    return DecodedMessage(ClientCommand.HELLO, {"req_id": "q1", "version": "1.0"})


def draft(kind, payload, connection_id=CID):
    return EventDraft(event_type=kind, connection_id=connection_id, payload=payload)


class TestApplicationEvents(unittest.TestCase):
    def test_command_draft(self):
        event = EventDraft.from_command(CID, hello())
        self.assertIs(event.event_type, EventType.COMMAND)
        self.assertEqual(event.connection_id, CID)
        self.assertIs(event.payload.command, ClientCommand.HELLO)
        self.assertEqual(event.payload.request_id, "q1")
        self.assertFalse(event.is_control)
        self.assertFalse(hasattr(event, "sequence"))

    def test_command_snapshot_and_detached_message(self):
        message = hello()
        event = EventDraft.from_command(CID, message)
        message.payload["req_id"] = "changed"
        with self.assertRaises(TypeError):
            event.payload.body["req_id"] = "changed"
        copy = event.payload.to_message()
        self.assertEqual(copy.payload["req_id"], "q1")
        copy.payload["req_id"] = "changed-again"
        self.assertEqual(event.payload.request_id, "q1")

    def test_command_schema_validation(self):
        with self.assertRaises(ValidationError):
            EventDraft.from_command(CID, DecodedMessage(ClientCommand.HELLO, {"req_id": "q1"}))
        with self.assertRaises(ValidationError):
            EventDraft.from_command(CID, DecodedMessage(ClientCommand.PONG, {"ping_id": "p1", "req_id": "q1"}))

    def test_wrong_message_direction(self):
        for command in (ServerMessage.PING, DiscoveryMessage.DISCOVER, "HELLO"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                CommandPayload.from_message(DecodedMessage(command, {}))
        with self.assertRaises(ValueError):
            CommandPayload.from_message(DecodedMessage(ClientCommand.HELLO, hello().payload, 3))

    def test_one_way_commands(self):
        for command, body in ((ClientCommand.PONG, {"ping_id": "p1"}),
                              (ClientCommand.PROGRESS, {"race_id": "race-1", "correct_chars": 4})):
            with self.subTest(command=command):
                event = EventDraft.from_command(CID, DecodedMessage(command, body))
                self.assertIsNone(event.payload.request_id)
                self.assertFalse(event.is_control)
                self.assertEqual(event.payload.to_message().payload, body)

    def test_sensitive_data_not_in_repr(self):
        secret = "NeverLogThisPassword123"
        event = EventDraft.from_command(CID, DecodedMessage(
            ClientCommand.LOGIN, {"req_id": "q2", "username": "alice", "password": secret}))
        self.assertNotIn(secret, repr(event))
        self.assertNotIn(secret, repr(event.payload))
        self.assertEqual(event.payload.to_message().payload["password"], secret)

    def test_connected_endpoint(self):
        event = draft(EventType.CONNECTED, ConnectedPayload("127.0.0.1", 19015))
        self.assertTrue(event.is_control)
        self.assertEqual((event.payload.host, event.payload.port), ("127.0.0.1", 19015))
        for host, port in (("bad-ip", 1), ("::1", 1), ("127.0.0.1", 0),
                           ("127.0.0.1", 65536), ("127.0.0.1", True)):
            with self.subTest(host=host, port=port), self.assertRaises(ValueError):
                ConnectedPayload(host, port)

    def test_protocol_violation_snapshot(self):
        error = ProtocolError(DraftErrorCode.INVALID_MESSAGE, "NeverLogRawMessage")
        event = EventDraft.from_protocol_error(CID, error)
        self.assertIs(event.payload.code, DraftErrorCode.INVALID_MESSAGE)
        self.assertIsNone(event.payload.field_name)
        self.assertTrue(event.is_control)
        self.assertNotIn("NeverLogRawMessage", repr(event))
        error.code = DraftErrorCode.INTERNAL_ERROR
        self.assertIs(event.payload.code, DraftErrorCode.INVALID_MESSAGE)

    def test_validation_violation_snapshot(self):
        error = ValidationError(DraftErrorCode.INVALID_ARGUMENT, "invalid", "version")
        event = EventDraft.from_protocol_error(CID, error)
        self.assertEqual(event.payload.field_name, "version")
        self.assertIs(event.payload.code, DraftErrorCode.INVALID_ARGUMENT)
        with self.assertRaises(ValueError):
            ProtocolViolationPayload.from_error(RuntimeError("not a protocol error"))

    def test_disconnect_and_shutdown(self):
        event = draft(EventType.DISCONNECT, DisconnectPayload("Peer disconnected"))
        self.assertTrue(event.is_control)
        shutdown = draft(EventType.SHUTDOWN, ShutdownPayload(), None)
        self.assertTrue(shutdown.is_control)
        self.assertIsNone(shutdown.connection_id)
        with self.assertRaises(ValueError):
            DisconnectPayload("  ")
        with self.assertRaises(ValueError):
            draft(EventType.SHUTDOWN, ShutdownPayload())

    def test_payload_type_mismatch(self):
        for kind, payload in ((EventType.COMMAND, DisconnectPayload("closed")),
                              (EventType.CONNECTED, ShutdownPayload()),
                              (EventType.DISCONNECT, {}),
                              ("COMMAND", CommandPayload.from_message(hello()))):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                draft(kind, payload)

    def test_connection_id_required(self):
        cases = ((EventType.CONNECTED, ConnectedPayload("127.0.0.1", 1)),
                 (EventType.COMMAND, CommandPayload.from_message(hello())),
                 (EventType.PROTOCOL_VIOLATION, ProtocolViolationPayload(DraftErrorCode.INVALID_MESSAGE)),
                 (EventType.DISCONNECT, DisconnectPayload("closed")))
        for kind, payload in cases:
            for cid in (None, "", "bad id", 123):
                with self.subTest(kind=kind, cid=cid), self.assertRaises(ValueError):
                    draft(kind, payload, cid)

    def test_admission_stamp(self):
        raw = EventDraft.from_command(CID, hello())
        event = ApplicationEvent.from_draft(raw, sequence=7, received_at_ns=1000)
        self.assertEqual((event.sequence, event.received_at_ns), (7, 1000))
        self.assertIs(event.event_type, raw.event_type)
        self.assertIs(event.payload, raw.payload)
        self.assertEqual(event.connection_id, CID)
        self.assertFalse(event.is_control)
        with self.assertRaises(ValueError):
            ApplicationEvent.from_draft(event, sequence=8, received_at_ns=1001)

    def test_invalid_stamp(self):
        raw = EventDraft.from_command(CID, hello())
        for seq, timestamp in ((0, 10), (-1, 10), (True, 10), (1, -1), (1, True), (1, 0.5)):
            with self.subTest(seq=seq, timestamp=timestamp), self.assertRaises(ValueError):
                ApplicationEvent.from_draft(raw, sequence=seq, received_at_ns=timestamp)

    def test_frozen_event_and_payload(self):
        raw = EventDraft.from_command(CID, hello())
        event = ApplicationEvent.from_draft(raw, sequence=1, received_at_ns=10)
        with self.assertRaises(FrozenInstanceError):
            raw.connection_id = "other"
        with self.assertRaises(FrozenInstanceError):
            event.sequence = 2
        with self.assertRaises(FrozenInstanceError):
            event.payload.command = ClientCommand.FINISH

    def test_timer_deadline_and_generation(self):
        timer = TimerPayload("timer-1", "RACE_TIMEOUT", "race-1", 2, 500)
        raw = draft(EventType.TIMER, timer, None)
        self.assertTrue(raw.is_control)
        with self.assertRaises(ValueError):
            ApplicationEvent.from_draft(raw, sequence=1, received_at_ns=499)
        event = ApplicationEvent.from_draft(raw, sequence=1, received_at_ns=500)
        self.assertEqual(event.payload.generation, 2)
        self.assertEqual(event.received_at_ns, 500)
        with self.assertRaises(ValueError):
            TimerPayload("timer-1", "RACE_TIMEOUT", "race-1", -1, 500)

    def test_completion_deep_snapshot(self):
        data = {"rows": [{"name": "Việt", "score": 12}], "meta": {"ok": True}}
        payload = CompletionPayload("job-1", "READ_RANKING", True, 3, data)
        event = draft(EventType.WORKER_COMPLETED, payload)
        data["rows"][0]["score"] = 99
        data["rows"].append({"score": 100})
        self.assertEqual(payload.data["rows"][0]["score"], 12)
        self.assertEqual(len(payload.data["rows"]), 1)
        with self.assertRaises(TypeError):
            payload.data["rows"][0]["score"] = 0
        copy = payload.copy_data()
        copy["rows"][0]["score"] = 0
        self.assertEqual(payload.copy_data()["rows"][0]["score"], 12)
        self.assertTrue(event.is_control)
        with self.assertRaises(ValueError):
            draft(EventType.WORKER_COMPLETED, payload, None)

    def test_completion_outcomes(self):
        failure = CompletionPayload("job-2", "SAVE_RACE", False,
                                    error_code=DraftErrorCode.PERSISTENCE_FAILED)
        event = draft(EventType.PERSISTENCE_COMPLETED, failure, None)
        self.assertTrue(event.is_control)
        self.assertFalse(event.payload.succeeded)
        for kwargs in ({"succeeded": False},
                       {"succeeded": True, "error_code": DraftErrorCode.INTERNAL_ERROR},
                       {"succeeded": False, "data": {"ok": True}, "error_code": DraftErrorCode.INTERNAL_ERROR},
                       {"succeeded": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                CompletionPayload("job-3", "TEST", **kwargs)

    def test_reject_non_json_and_recursive_payloads(self):
        cycle = {}
        cycle["self"] = cycle
        for data in ({"obj": object()}, {"n": float("nan")}, {"n": float("inf")},
                     {1: "bad key"}, {"s": "\ud800"}, {"set": {1, 2}}, cycle):
            with self.subTest(data_type=type(data)), self.assertRaises(ValueError):
                CompletionPayload("job-1", "TEST", True, data=data)

    def test_control_classification_no_reordering(self):
        cases = ((EventType.CONNECTED, ConnectedPayload("127.0.0.1", 1), CID),
                 (EventType.COMMAND, CommandPayload.from_message(hello()), CID),
                 (EventType.PROTOCOL_VIOLATION, ProtocolViolationPayload(DraftErrorCode.INVALID_MESSAGE), CID),
                 (EventType.DISCONNECT, DisconnectPayload("closed"), CID),
                 (EventType.TIMER, TimerPayload("t1", "TIMEOUT", "r1", 0, 0), None),
                 (EventType.WORKER_COMPLETED, CompletionPayload("j1", "READ", True), None),
                 (EventType.PERSISTENCE_COMPLETED, CompletionPayload("j2", "SAVE", True), None),
                 (EventType.SHUTDOWN, ShutdownPayload(), None))
        events = [ApplicationEvent.from_draft(draft(kind, payload, cid), sequence=i, received_at_ns=100)
                  for i, (kind, payload, cid) in enumerate(cases, 1)]
        self.assertEqual({event.event_type for event in events}, set(EventType))
        self.assertEqual([event.sequence for event in events], list(range(1, 9)))
        self.assertEqual([event.is_control for event in events], [True, False] + [True] * 6)


if __name__ == "__main__":
    unittest.main()
