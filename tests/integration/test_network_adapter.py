"""Loopback tests for TCP event admission and connection cleanup."""

import socket
import threading
import unittest

from common.error_codes import ErrorCode
from server.application.event_admission import EventAdmission
from server.application.events import EventType
from server.application.network_adapter import NetworkAdapter
from server.config import ServerConfig


HELLO = b'HELLO|{"req_id":"hello-1","version":"1.0"}\n'


class TestNetworkAdapter(unittest.TestCase):
    def start(self, admission):
        adapter = NetworkAdapter(ServerConfig("127.0.0.1", 0, 4), admission)
        failures = []

        def serve():
            try:
                adapter.serve_forever()
            except Exception as exc:
                failures.append(exc)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()

        def cleanup():
            adapter.stop()
            thread.join(6)
            self.assertFalse(thread.is_alive())

        self.addCleanup(cleanup)
        self.assertTrue(adapter.server.ready.wait(5))
        return adapter, thread, failures

    def take(self, admission, event_type):
        event = admission.take(timeout=5)
        self.assertIsNotNone(event)
        self.assertIs(event.event_type, event_type)
        return event

    def test_first_frame_violation_and_eof_keep_fifo(self):
        admission = EventAdmission()
        adapter, _, failures = self.start(admission)
        with socket.create_connection(adapter.server.bound_address, timeout=5) as peer:
            peer.sendall(HELLO + b"HELLO|{\n")
            peer.shutdown(socket.SHUT_WR)
            events = [
                self.take(admission, kind) for kind in (
                    EventType.CONNECTED, EventType.COMMAND,
                    EventType.PROTOCOL_VIOLATION, EventType.DISCONNECT,
                )
            ]
        self.assertEqual(len({event.connection_id for event in events}), 1)
        self.assertEqual([event.sequence for event in events], [1, 2, 3, 4])
        self.assertEqual(events[1].payload.request_id, "hello-1")
        self.assertIs(events[2].payload.code, ErrorCode.INVALID_MESSAGE)
        self.assertIsNone(adapter.server.manager.get(events[0].connection_id))
        self.assertIsNone(admission.take_nowait())
        self.assertEqual(failures, [])

    def test_shutdown_posts_disconnect_before_listener_returns(self):
        admission = EventAdmission()
        adapter, thread, failures = self.start(admission)
        with socket.create_connection(adapter.server.bound_address, timeout=5):
            opened = self.take(admission, EventType.CONNECTED)
            adapter.stop()
            thread.join(6)
            self.assertFalse(thread.is_alive())
        closed = self.take(admission, EventType.DISCONNECT)
        self.assertEqual(opened.connection_id, closed.connection_id)
        self.assertIsNone(admission.take_nowait())
        self.assertEqual(failures, [])

    def test_normal_capacity_rejection_closes_client_and_posts_disconnect(self):
        admission = EventAdmission(normal_capacity=1)
        adapter, _, failures = self.start(admission)
        with socket.create_connection(adapter.server.bound_address, timeout=5) as peer:
            # CONNECTED occupies the sole normal-capacity slot until cleanup.
            peer.sendall(HELLO)
            try:
                self.assertEqual(peer.recv(1), b"")
            except (ConnectionResetError, ConnectionAbortedError):
                pass
        opened = self.take(admission, EventType.CONNECTED)
        closed = self.take(admission, EventType.DISCONNECT)
        self.assertEqual(opened.connection_id, closed.connection_id)
        self.assertIn("NORMAL_FULL", closed.payload.reason)
        self.assertIsNone(admission.take_nowait())
        self.assertEqual(failures, [])

    def test_sealed_admission_rejects_connection_and_reports_failure(self):
        admission = EventAdmission()
        admission.seal()
        adapter, thread, failures = self.start(admission)
        with socket.create_connection(adapter.server.bound_address, timeout=5):
            thread.join(6)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], RuntimeError)
        self.assertEqual(adapter.server.manager.count, 0)
        self.assertIsNone(admission.take_nowait())
