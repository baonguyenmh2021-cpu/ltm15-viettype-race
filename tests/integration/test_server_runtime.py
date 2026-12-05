"""Loopback checks for the composed server and its lifecycle."""

import socket
import threading
import unittest
from queue import Queue

from common.commands import ClientCommand, ServerMessage
from common.constants import PROTOCOL_VERSION
from common.protocol import decode_message, encode_message
from server.config import ServerConfig
from server.runtime import ServerRuntime


class TestServerRuntime(unittest.TestCase):
    def start_runtime(self):
        runtimes = Queue(maxsize=1)
        results = Queue(maxsize=1)

        def supervise():
            runtime = ServerRuntime(ServerConfig("127.0.0.1", 0, 4))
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
