"""LTM15 - VietType Race: N04.5 ClientSession contract tests.

Reconstructed expanded suite (15 tests), not the recovered original.
Uses real IPv4 loopback TCP sockets and the existing VTRP codec.
Expected public API: ClientSession(host, port), connect(), close(),
send_request(command, payload, timeout=...), send_one_way(command, payload),
poll(). A poll result must expose RequestResult and/or DecodedMessage objects
(directly or inside a tuple, list, mapping or dataclass).

Run from repository root:
    python -m unittest tests.unit.test_client_session -v
"""

import inspect
import json
import socket
import threading
import time
import unittest
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from queue import Empty, Queue
from unittest.mock import patch

from client.network.client_session import ClientSession
from client.network.request_tracker import RequestResult, RequestStatus
from client.network.send_worker import ClientSendWorker, SubmitResult
from common.commands import ClientCommand, ServerMessage
from common.constants import MAX_TCP_FRAME_BYTES, PROTOCOL_VERSION
from common.protocol import DecodedMessage, decode_message, encode_message

HOST = "127.0.0.1"
WAIT_SECONDS = 5.0


class LoopbackPeer:
    """Scripted server: answer HELLO automatically, record other requests.

    Test code controls subsequent responses, so timeout and error cases
    do not depend on random packet loss or an external server.
    """

    def __init__(self, case):
        self.case = case
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        case.addCleanup(self.close)
        self.listener.bind((HOST, 0))
        self.listener.listen(1)
        self.listener.settimeout(0.1)
        self.endpoint = self.listener.getsockname()
        self.messages = Queue()
        self.errors = Queue()
        self.accepted = threading.Event()
        self.stopping = threading.Event()
        self.disconnected = threading.Event()
        self.connection = None
        self.send_lock = threading.Lock()
        self.thread = threading.Thread(target=self.run, name="session-test-peer", daemon=True)
        self.thread.start()

    def run(self):
        try:
            while not self.stopping.is_set():
                try:
                    conn, _ = self.listener.accept()
                    break
                except socket.timeout:
                    continue
            else:
                return

            with conn:
                self.connection = conn
                conn.settimeout(0.1)
                self.accepted.set()
                buffer = bytearray()
                while not self.stopping.is_set():
                    try:
                        data = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        if buffer and not self.stopping.is_set():
                            raise AssertionError("Client disconnected with an incomplete frame")
                        break
                    buffer.extend(data)
                    while b"\n" in buffer:
                        raw, _, rest = buffer.partition(b"\n")
                        buffer = bytearray(rest)
                        if len(raw) > MAX_TCP_FRAME_BYTES:
                            raise AssertionError("Oversized client frame")
                        message = decode_message(bytes(raw), from_client=True)
                        self.messages.put(message)
                        if message.command == ClientCommand.HELLO:
                            self.reply_ok(message, {
                                "version": PROTOCOL_VERSION,
                                "mode": "NETWORK_SMOKE_TEST",
                            })
                    if len(buffer) > MAX_TCP_FRAME_BYTES:
                        raise AssertionError("Oversized incomplete client frame")
        except OSError as error:
            if not self.stopping.is_set():
                self.errors.put(error)
        except Exception as error:
            self.errors.put(error)
        finally:
            self.disconnected.set()

    def receive(self, command, timeout=WAIT_SECONDS):
        try:
            message = self.messages.get(timeout=timeout)
        except Empty:
            self.case.fail(f"No {command.value} frame received by peer")
        self.case.assertEqual(message.command, command)
        return message

    def send(self, frame):
        self.case.assertTrue(self.accepted.wait(WAIT_SECONDS), "No TCP peer")
        with self.send_lock:
            self.connection.sendall(frame)

    def reply_ok(self, request, data=None, **overrides):
        payload = {
            "req_id": request.payload["req_id"],
            "cmd": request.command.value,
            "data": {} if data is None else data,
        }
        payload.update(overrides)
        self.send(encode_message(ServerMessage.OK, payload))

    def reply_err(self, request, code=3):
        # Numeric code 3 is a diagnostic value; no new error mapping is frozen.
        frame = (f'ERR|{code}|' + json.dumps({
            "req_id": request.payload["req_id"],
            "cmd": request.command.value,
            "message": "Request rejected by test peer",
        }, separators=(",", ":")) + "\n").encode("utf-8")
        self.send(frame)

    def disconnect(self):
        self.stopping.set()
        if self.connection is not None:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        # May run after a setup failure; cleanup must be idempotent.
        if hasattr(self, "stopping"):
            self.disconnect()
        self.listener.close()
        if hasattr(self, "thread"):
            self.thread.join(timeout=WAIT_SECONDS)
            self.case.assertFalse(self.thread.is_alive(), "Test peer failed to stop")
            self.case.assertTrue(self.errors.empty(), "Peer error: " + repr(list(self.errors.queue)))


def unpack_poll(value, seen=None):
    """Read result/event containers without assuming a particular batch class.

    Never treat a request's embedded response as an unsolicited event.
    Unknown result types are not counted as passing observations.
    """
    if seen is None:
        seen = set()
    if value is None or id(value) in seen:
        return
    seen.add(id(value))
    if isinstance(value, (RequestResult, DecodedMessage)):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from unpack_poll(item, seen)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from unpack_poll(item, seen)
    elif is_dataclass(value) and not isinstance(value, type):
        for field in fields(value):
            yield from unpack_poll(getattr(value, field.name), seen)


class TestClientSession(unittest.TestCase):
    """Public API and behavior tests, not dependent on private field names."""

    def open_session(self):
        peer = LoopbackPeer(self)
        session = ClientSession(*peer.endpoint)
        self.addCleanup(session.close)
        session.connect()
        self.assertTrue(peer.accepted.wait(WAIT_SECONDS))
        hello = peer.receive(ClientCommand.HELLO)
        self.assertEqual(hello.payload["version"], PROTOCOL_VERSION)
        self.assertIsInstance(hello.payload["req_id"], str)
        self.assertTrue(hello.payload["req_id"])
        # Give a nonblocking handshake implementation a chance to dispatch
        # its HELLO response. Synchronous connect implementations also work.
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            session.poll()
            time.sleep(0.01)
        return session, peer, hello

    def request(self, session, command=ClientCommand.GET_PROFILE, payload=None, timeout=3.0):
        """Permit the two common timeout parameter spellings only."""
        method = session.send_request
        params = inspect.signature(method).parameters
        kwargs = {}
        for name in ("timeout", "timeout_seconds", "request_timeout"):
            if name in params:
                kwargs[name] = timeout
                break
        else:
            if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kwargs["timeout"] = timeout
            else:
                self.fail("send_request exposes no supported timeout parameter; inspect ClientSession API")
        return method(command, {} if payload is None else payload, **kwargs)

    def wait_for(self, session, predicate, timeout=WAIT_SECONDS):
        observed = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            batch = session.poll()
            observed.extend(unpack_poll(batch))
            for item in observed:
                if predicate(item):
                    return item
            time.sleep(0.01)
        self.fail("Expected poll result not observed. Observed: " + repr(observed))

    def wait_result(self, session, request, status):
        request_id = request.payload["req_id"]
        result = self.wait_for(session, lambda item: isinstance(item, RequestResult)
                               and item.request.request_id == request_id)
        self.assertEqual(result.status, status)
        self.assertEqual(result.request.command, request.command)
        return result

    def collect(self, session, duration=0.25):
        items = []
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            items.extend(unpack_poll(session.poll()))
            time.sleep(0.01)
        return items

    # CS01 - Public methods are exposed.
    def test_public_api(self):
        for name in ("connect", "send_request", "send_one_way", "poll", "close"):
            with self.subTest(method=name):
                self.assertTrue(callable(getattr(ClientSession, name, None)))

    # CS02 - Closing an unused session is safe and idempotent.
    def test_close_before_connect(self):
        session = ClientSession(HOST, 19015)
        self.addCleanup(session.close)
        session.close()
        session.close()

    # CS03 - Actual connection and cleanup.
    def test_connect_and_close(self):
        session, peer, _ = self.open_session()
        session.close()
        self.assertTrue(peer.disconnected.wait(WAIT_SECONDS), "Peer did not observe EOF")
        session.close()

    # CS04 - HELLO must be the first frame with the correct version and ID.
    def test_hello_handshake(self):
        session, peer, hello = self.open_session()
        self.assertEqual(hello.command, ClientCommand.HELLO)
        self.request(session)
        request = peer.receive(ClientCommand.GET_PROFILE)
        self.assertNotEqual(request.payload["req_id"], hello.payload["req_id"])
        peer.reply_ok(request)
        self.wait_result(session, request, RequestStatus.OK)

    # CS05 - Request payload, OK and correlation.
    def test_request_ok(self):
        session, peer, _ = self.open_session()
        self.request(session, ClientCommand.GET_ROOM, {"room_id": "room-1"})
        request = peer.receive(ClientCommand.GET_ROOM)
        self.assertEqual(request.payload["room_id"], "room-1")
        peer.reply_ok(request, {"room_id": "room-1"})
        result = self.wait_result(session, request, RequestStatus.OK)
        self.assertEqual(result.response.payload["data"]["room_id"], "room-1")

    # CS06 - ERR retains numeric code and message.
    def test_request_err(self):
        session, peer, _ = self.open_session()
        self.request(session)
        request = peer.receive(ClientCommand.GET_PROFILE)
        peer.reply_err(request)
        result = self.wait_result(session, request, RequestStatus.ERR)
        self.assertEqual(result.response.error_code, 3)
        self.assertEqual(result.response.payload["message"], "Request rejected by test peer")

    # CS07 - A completed ID cannot be reused on the same connection.
    def test_unique_request_ids(self):
        session, peer, hello = self.open_session()
        ids = {hello.payload["req_id"]}
        for _ in range(3):
            self.request(session)
            request = peer.receive(ClientCommand.GET_PROFILE)
            rid = request.payload["req_id"]
            self.assertNotIn(rid, ids)
            ids.add(rid)
            peer.reply_ok(request)
            self.wait_result(session, request, RequestStatus.OK)

    # CS08 - Unrelated response cannot complete a live request.
    def test_unknown_response_id(self):
        session, peer, _ = self.open_session()
        self.request(session)
        request = peer.receive(ClientCommand.GET_PROFILE)
        peer.reply_ok(request, req_id="unknown-test-id")
        observations = self.collect(session)
        self.assertFalse(any(isinstance(item, RequestResult)
                             and item.request.request_id == request.payload["req_id"]
                             for item in observations))
        peer.reply_ok(request)
        self.wait_result(session, request, RequestStatus.OK)

    # CS09 - Duplicate responses must not produce another completion.
    def test_duplicate_response(self):
        session, peer, _ = self.open_session()
        self.request(session)
        request = peer.receive(ClientCommand.GET_PROFILE)
        peer.reply_ok(request)
        self.wait_result(session, request, RequestStatus.OK)
        peer.reply_ok(request)
        observations = self.collect(session)
        self.assertFalse(any(isinstance(item, RequestResult)
                             and item.request.request_id == request.payload["req_id"]
                             for item in observations))

    # CS10 - Timeout is terminal; late OK must not revive the request.
    def test_request_timeout_and_late_response(self):
        session, peer, _ = self.open_session()
        self.request(session, timeout=0.5)
        request = peer.receive(ClientCommand.GET_PROFILE)
        result = self.wait_result(session, request, RequestStatus.TIMEOUT)
        self.assertIsNone(result.response)
        peer.reply_ok(request)
        observations = self.collect(session)
        self.assertFalse(any(isinstance(item, RequestResult)
                             and item.request.request_id == request.payload["req_id"]
                             for item in observations))

    # CS11 - Disconnect cancels a pending request instead of reporting OK.
    def test_disconnect_cancels_pending_request(self):
        session, peer, _ = self.open_session()
        self.request(session, timeout=10.0)
        request = peer.receive(ClientCommand.GET_PROFILE)
        peer.disconnect()
        self.wait_result(session, request, RequestStatus.CANCELLED)

    # CS12 - Both one-way commands go out without req_id.
    def test_one_way_commands(self):
        session, peer, _ = self.open_session()
        payloads = (
            (ClientCommand.PROGRESS, {"race_id": "race-1", "correct_chars": 12}),
            (ClientCommand.PONG, {"ping_id": "ping-1"}),
        )
        for command, payload in payloads:
            with self.subTest(command=command):
                session.send_one_way(command, payload)
                request = peer.receive(command)
                self.assertNotIn("req_id", request.payload)
                self.assertEqual(request.payload, payload)

    # CS13 - An unsolicited event is delivered independently of request results.
    def test_incoming_event(self):
        session, peer, _ = self.open_session()
        peer.send(encode_message(ServerMessage.CHAT_MESSAGE, {
            "content": "Xin chào Việt Nam",
        }))
        event = self.wait_for(session, lambda item: isinstance(item, DecodedMessage)
                              and item.command == ServerMessage.CHAT_MESSAGE)
        self.assertEqual(event.payload["content"], "Xin chào Việt Nam")

    # CS14 - FULL must not silently send the frame or report successful delivery.
    def test_outgoing_queue_full(self):
        session, peer, _ = self.open_session()
        with patch.object(ClientSendWorker, "submit", return_value=SubmitResult.FULL) as submit:
            try:
                result = self.request(session)
            except (BufferError, RuntimeError, OSError):
                # Raising an explicit admission failure is a valid API policy.
                pass
            else:
                if result is True or result is SubmitResult.ACCEPTED:
                    self.fail("Queue FULL was reported as accepted")
            submit.assert_called_once()
        with self.assertRaises(Empty):
            peer.messages.get(timeout=0.2)
        # A later request must still work if the session permits recovery.
        # A session that closes on overflow must reject it rather than send.
        try:
            self.request(session)
        except (RuntimeError, OSError):
            self.assertTrue(peer.disconnected.wait(WAIT_SECONDS))
        else:
            request = peer.receive(ClientCommand.GET_PROFILE)
            peer.reply_ok(request)
            self.wait_result(session, request, RequestStatus.OK)

    # CS15 - Both client workers must terminate after session.close().
    def test_worker_shutdown(self):
        before = set(threading.enumerate())
        session, peer, _ = self.open_session()
        workers = [thread for thread in threading.enumerate() if thread not in before
                   and thread.name in ("client-send-worker", "client-receive-worker")]
        self.assertEqual({thread.name for thread in workers},
                         {"client-send-worker", "client-receive-worker"})
        session.close()
        for thread in workers:
            thread.join(timeout=WAIT_SECONDS)
            self.assertFalse(thread.is_alive(), f"{thread.name} still running")
        self.assertTrue(peer.disconnected.wait(WAIT_SECONDS))


if __name__ == "__main__":
    unittest.main()
