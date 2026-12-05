"""Loopback checks for the composed server and its lifecycle."""

import socket
import threading
import time
import unittest
from queue import Queue

from common.commands import ClientCommand, ServerMessage
from common.constants import PROTOCOL_VERSION
from common.error_codes import ErrorCode
from common.protocol import decode_message, encode_message
from server.config import ServerConfig
from server.runtime import ServerRuntime


class TestServerRuntime(unittest.TestCase):
    def start_runtime(self, *, enable_guest=False):
        runtimes = Queue(maxsize=1)
        results = Queue(maxsize=1)

        def supervise():
            config = ServerConfig("127.0.0.1", 0, 4, enable_guest=enable_guest)
            runtime = ServerRuntime(config)
            runtimes.put(runtime)
            results.put((runtime.run(), runtime.lifecycle.report))

        supervisor = threading.Thread(target=supervise, daemon=True)
        supervisor.start()
        runtime = runtimes.get(timeout=5)

        def cleanup():
            runtime.request_shutdown()
            supervisor.join(12)
            self.assertFalse(supervisor.is_alive())

        self.addCleanup(cleanup)
        self.assertTrue(runtime.ready.wait(5))
        return runtime, results

    def test_graceful_shutdown_cleans_active_tcp_connection(self):
        runtime, results = self.start_runtime()
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                for request_id in ("first", "second"):
                    peer.sendall(encode_message(ClientCommand.HELLO, {
                        "req_id": request_id,
                        "version": PROTOCOL_VERSION,
                    }))
                    frame = reader.readline()
                    self.assertTrue(frame.endswith(b"\n"))
                    response = decode_message(frame[:-1], from_client=False)
                    self.assertIs(response.command, ServerMessage.OK)
                    self.assertEqual(response.payload["req_id"], request_id)
                    self.assertEqual(response.payload["data"]["mode"], "NETWORK_SMOKE_TEST")

                runtime.request_shutdown()
                success, report = results.get(timeout=12)
                self.assertEqual(reader.read(1), b"")

        self.assertTrue(success, report)
        self.assertTrue(report.clean)
        self.assertEqual(report.shutdown_sequence, 4)
        self.assertTrue(report.producers_quiesced)
        self.assertFalse(report.coordinator_alive)
        self.assertEqual(report.pending_events, 0)
        self.assertEqual(runtime.network.server.manager.count, 0)

    def test_unexpected_listener_exit_fails_runtime(self):
        runtime, results = self.start_runtime()
        runtime.network.stop()
        success, report = results.get(timeout=12)
        self.assertFalse(success)
        self.assertTrue(report.producers_quiesced)
        self.assertEqual(report.pending_events, 0)
        self.assertFalse(report.coordinator_alive)

    def test_protocol_violation_suppresses_later_hello_on_same_socket(self):
        runtime, _ = self.start_runtime()
        frame = encode_message(ClientCommand.HELLO, {
            "req_id": "after-bad-frame",
            "version": PROTOCOL_VERSION,
        })
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            peer.sendall(b"HELLO|{\n" + frame)
            try:
                self.assertEqual(peer.recv(1), b"")
            except (ConnectionResetError, ConnectionAbortedError):
                pass

        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as healthy:
            healthy.sendall(frame)
            with healthy.makefile("rb") as reader:
                response = decode_message(reader.readline()[:-1], from_client=False)
            self.assertIs(response.command, ServerMessage.OK)

    def exchange(self, peer, reader, command, request_id, **payload):
        peer.sendall(encode_message(command, {"req_id": request_id, **payload}))
        frame = reader.readline()
        self.assertTrue(frame.endswith(b"\n"))
        result = decode_message(frame[:-1], from_client=False)
        self.assertEqual(result.payload["req_id"], request_id)
        self.assertEqual(result.payload["cmd"], command.value)
        return result

    def assert_error(self, response, code):
        self.assertIs(response.command, ServerMessage.ERR)
        self.assertEqual(response.error_code, code)

    def test_guest_requires_hello_and_returns_identity(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "early", nickname="Nguyễn",
                ), ErrorCode.INVALID_STATE)
                hello = self.exchange(
                    peer, reader, ClientCommand.HELLO, "hello", version=PROTOCOL_VERSION,
                )
                self.assertIs(hello.command, ServerMessage.OK)
                self.assertEqual(hello.payload["data"], {
                    "version": PROTOCOL_VERSION, "server_name": "VietType Race",
                })
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.HELLO, "hello-again", version=PROTOCOL_VERSION,
                ), ErrorCode.INVALID_STATE)
                guest = self.exchange(
                    peer, reader, ClientCommand.GUEST, "guest", nickname="Nguyễn",
                )
                self.assertIs(guest.command, ServerMessage.OK)
                data = guest.payload["data"]
                self.assertEqual(set(data), {"session_id", "display_name", "role"})
                self.assertTrue(data["session_id"])
                self.assertEqual(data["display_name"], "Nguyễn")
                self.assertEqual(data["role"], "GUEST")
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "again", nickname="Khách khác",
                ), ErrorCode.INVALID_STATE)

    def test_version_mismatch_does_not_advance_guest_negotiation(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.HELLO, "old", version="999.0",
                ), ErrorCode.VERSION_MISMATCH)
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "early", nickname="Khách",
                ), ErrorCode.INVALID_STATE)
                hello = self.exchange(
                    peer, reader, ClientCommand.HELLO, "correct", version=PROTOCOL_VERSION,
                )
                self.assertIs(hello.command, ServerMessage.OK)

    def test_guest_nickname_is_unique_until_disconnect(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        address = runtime.network.server.bound_address
        with socket.create_connection(address, timeout=5) as second:
            with second.makefile("rb") as second_reader:
                reply = self.exchange(
                    second, second_reader, ClientCommand.HELLO, "second", version=PROTOCOL_VERSION,
                )
                self.assertIs(reply.command, ServerMessage.OK)
                with socket.create_connection(address, timeout=5) as first:
                    with first.makefile("rb") as first_reader:
                        reply = self.exchange(
                            first, first_reader, ClientCommand.HELLO, "first", version=PROTOCOL_VERSION,
                        )
                        self.assertIs(reply.command, ServerMessage.OK)
                        original = self.exchange(
                            first, first_reader, ClientCommand.GUEST, "guest", nickname="Ánh",
                        )
                        self.assertIs(original.command, ServerMessage.OK)
                        self.assert_error(self.exchange(
                            second, second_reader, ClientCommand.GUEST, "taken", nickname=" a\u0301nh ",
                        ), ErrorCode.NICKNAME_EXISTS)

                deadline = time.monotonic() + 5
                attempt = 0
                while time.monotonic() < deadline:
                    attempt += 1
                    reply = self.exchange(
                        second, second_reader, ClientCommand.GUEST, f"retry-{attempt}", nickname="Ánh",
                    )
                    if reply.command is ServerMessage.OK:
                        self.assertNotEqual(reply.payload["data"]["session_id"],
                                            original.payload["data"]["session_id"])
                        return
                    self.assert_error(reply, ErrorCode.NICKNAME_EXISTS)
                    time.sleep(0.02)
                self.fail("Nickname was not released after the first connection closed.")
