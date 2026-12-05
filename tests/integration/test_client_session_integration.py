"""LTM15 - VietType Race: N04.6 ClientSession integration tests.

Author: Nguyen
Run from the repository root:
    python -m unittest discover -s tests/integration \
        -p test_client_session_integration.py -v

Use the production TCP/UDP components and diagnostic message handlers,
not a fake server. All sockets bind to IPv4 loopback and ephemeral ports.
The CLI supervisor is already covered separately by test_udp_discovery.py.
"""

import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.send_worker import SubmitResult
from client.network.request_tracker import RequestResult, RequestStatus
from client.network.udp_discovery import (
    UDPDiscoveryClient,
    parse_manual_endpoint,
)
from common.commands import ClientCommand, ServerMessage
from common.constants import PROTOCOL_VERSION
from server.__main__ import handle_error, handle_message
from server.config import ServerConfig
from server.network.tcp_server import TCPServer
from server.network.udp_discovery import UDPDiscoveryServer


HOST = "127.0.0.1"
SERVER_NAME = "VietType Race N04 Integration"
WAIT_SECONDS = 5.0
JOIN_SECONDS = 15.0


class TestClientSessionIntegration(unittest.TestCase):
    """Real client/server interaction in diagnostic mode."""

    def setUp(self):
        self.tcp = TCPServer(
            config=ServerConfig(host=HOST, port=0, max_clients=2),
            on_message=handle_message,
            on_error=handle_error,
        )
        self.tcp_thread = self.start_service(self.tcp, "n04-tcp")
        self.assertIsNotNone(self.tcp.bound_address)
        self.endpoint = self.tcp.bound_address

    def start_service(self, service, name):
        """Start a production listener and register deterministic cleanup."""
        errors = []

        def run():
            try:
                service.serve_forever()
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=run, name=name, daemon=False)

        def cleanup():
            service.stop()
            if thread.ident is not None:
                thread.join(timeout=JOIN_SECONDS)
                self.assertFalse(thread.is_alive(), f"{name} still alive")
            self.assertEqual(errors, [], f"{name} failed: {errors!r}")
            if isinstance(service, TCPServer):
                self.assertEqual(service.manager.count, 0)

        self.addCleanup(cleanup)
        thread.start()
        self.assertTrue(service.ready.wait(timeout=WAIT_SECONDS),
                        f"{name} did not become ready")
        self.assertTrue(thread.is_alive(), f"{name} exited during startup")
        return thread

    def start_discovery(self, loss=0.0):
        udp = UDPDiscoveryServer(
            host=HOST,
            udp_port=0,
            tcp_port=self.endpoint[1],
            server_name=SERVER_NAME,
            loss=loss,
        )
        self.start_service(udp, "n04-udp")
        self.assertIsNotNone(udp.bound_address)
        return UDPDiscoveryClient(
            udp_port=udp.bound_address[1],
            broadcast_address=HOST,
            timeout=0.4,
        )

    def new_session(self, endpoint=None):
        if endpoint is None:
            endpoint = self.endpoint
        session = ClientSession(*endpoint, connect_timeout=3.0,
                                io_timeout=0.5)
        self.addCleanup(self.close_session, session)
        return session

    def close_session(self, session):
        session.close()
        self.assert_session_closed(session)

    def assert_session_closed(self, session):
        self.assertTrue(session.is_closed)
        self.assertFalse(session.is_ready)
        self.assertEqual(session.pending_count, 0)
        # White-box check only for resource cleanup. All protocol operations
        # use the public ClientSession API.
        for worker in (session._sender, session._receiver):
            if worker is not None:
                self.assertFalse(worker.is_alive(), worker.name)

    def assert_hello(self, session, result):
        self.assertIsInstance(result, RequestResult)
        self.assertIs(result.status, RequestStatus.OK)
        self.assertTrue(result.succeeded)
        self.assertIs(result.request.command, ClientCommand.HELLO)
        self.assertIsNotNone(result.response)
        self.assertIs(result.response.command, ServerMessage.OK)
        self.assertEqual(result.response.payload["req_id"],
                         result.request.request_id)
        self.assertEqual(result.response.payload["cmd"], "HELLO")
        self.assertEqual(result.response.payload["data"]["version"],
                         PROTOCOL_VERSION)
        self.assertEqual(result.response.payload["data"]["mode"],
                         "NETWORK_SMOKE_TEST")
        self.assertTrue(session.is_ready)
        self.assertEqual(session.pending_count, 0)

    def connect(self, session):
        result = session.connect(hello_timeout=3.0)
        self.assert_hello(session, result)
        return result

    def wait_count(self, expected):
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if self.tcp.manager.count == expected:
                return
            time.sleep(0.01)
        self.assertEqual(self.tcp.manager.count, expected)

    def poll_until_disconnected(self, session):
        items = []
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            batch = session.poll()
            items.extend(batch.items)
            if batch.disconnected:
                return items, batch
            time.sleep(0.01)
        self.fail("ClientSession did not report disconnection")

    # CSI01: Direct TCP and automatic VTRP negotiation.
    def test_direct_connection_and_hello(self):
        session = self.new_session()
        self.assertFalse(session.is_ready)
        self.connect(session)
        self.assertEqual(session.endpoint, self.endpoint)
        self.wait_count(1)
        batch = session.poll()
        self.assertEqual(batch.items, ())
        self.assertFalse(batch.disconnected)
        self.assertIsNone(batch.failure)
        self.close_session(session)
        self.wait_count(0)

    # CSI02: Discover a real UDP listener, then connect via ClientSession.
    def test_discovery_to_client_session(self):
        discovery = self.start_discovery()
        found = discovery.discover()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].endpoint, self.endpoint)
        self.assertEqual(found[0].server_name, SERVER_NAME)
        session = self.new_session(found[0].endpoint)
        self.connect(session)
        self.wait_count(1)
        self.close_session(session)
        self.wait_count(0)

    # CSI03: Total simulated HERE loss cannot prevent manual TCP access.
    def test_total_udp_loss_manual_connection(self):
        discovery = self.start_discovery(loss=1.0)
        self.assertEqual(discovery.discover(), ())
        endpoint = parse_manual_endpoint(HOST, str(self.endpoint[1]))
        session = self.new_session(endpoint)
        self.connect(session)
        self.close_session(session)
        self.wait_count(0)

    # CSI04: Two independent sessions negotiate concurrently.
    def test_concurrent_clients(self):
        sessions = [self.new_session(), self.new_session()]
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(s.connect, hello_timeout=3.0)
                       for s in sessions]
            results = [f.result(timeout=10) for f in futures]
        for session, result in zip(sessions, results):
            self.assert_hello(session, result)
        self.wait_count(2)
        self.assertEqual(len(self.tcp.manager.snapshot()), 2)
        self.close_session(sessions[0])
        self.wait_count(1)
        self.assertTrue(sessions[1].is_ready)
        self.assertFalse(sessions[1].poll().disconnected)
        self.close_session(sessions[1])
        self.wait_count(0)

    # CSI05: Full server rejects an extra client; a released slot is reusable.
    def test_capacity_and_slot_reuse(self):
        first = self.new_session()
        second = self.new_session()
        self.connect(first)
        self.connect(second)
        self.wait_count(2)

        rejected = self.new_session()
        # The diagnostic TCP server closes a rejected connection without ERR.
        # Windows may report either reset or abort instead of EOF.
        with self.assertRaises((ConnectionError, RequestSubmissionError)) as ctx:
            rejected.connect(hello_timeout=3.0)
        if isinstance(ctx.exception, RequestSubmissionError):
            self.assertIs(ctx.exception.result, SubmitResult.CLOSED)
        self.assert_session_closed(rejected)
        self.assertEqual(self.tcp.manager.count, 2)

        self.close_session(first)
        self.wait_count(1)
        replacement = self.new_session()
        self.connect(replacement)
        self.wait_count(2)
        self.assertTrue(second.is_ready)
        self.close_session(replacement)
        self.close_session(second)
        self.wait_count(0)

    # CSI06: Only the client's version changes; the real server rejects it.
    def test_incompatible_protocol_version(self):
        session = self.new_session()
        with patch("client.network.client_session.PROTOCOL_VERSION", "999.0"):
            with self.assertRaises(ConnectionError):
                session.connect(hello_timeout=3.0)
        self.assert_session_closed(session)
        self.wait_count(0)
        # A rejected handshake must not stop the TCP listener.
        valid = self.new_session()
        self.connect(valid)
        self.close_session(valid)
        self.wait_count(0)

    # CSI07: In diagnostic mode business commands close the connection.
    # This verifies the cancellation path, not a real GUEST implementation.
    def test_unsupported_business_request_disconnects(self):
        session = self.new_session()
        self.connect(session)
        request = session.send_request(ClientCommand.GUEST,
                                       {"nickname": "Nguyễn"}, timeout=15.0)
        items, batch = self.poll_until_disconnected(session)
        results = [item for item in items if isinstance(item, RequestResult)
                   and item.request.request_id == request.request_id]
        self.assertEqual(len(results), 1)
        self.assertIs(results[0].status, RequestStatus.CANCELLED)
        self.assertIsNone(results[0].response)
        self.assertTrue(batch.disconnected)
        self.assertEqual(session.pending_count, 0)
        self.assertFalse(session.is_ready)
        # Subsequent polls must not emit the same cancellation again.
        self.assertEqual(session.poll().items, ())
        self.close_session(session)
        self.wait_count(0)

    # CSI08: A real server stop closes an active session and all workers.
    def test_server_shutdown_with_active_client(self):
        session = self.new_session()
        self.connect(session)
        self.wait_count(1)
        self.tcp.stop()
        self.tcp_thread.join(timeout=JOIN_SECONDS)
        self.assertFalse(self.tcp_thread.is_alive())
        self.assertEqual(self.tcp.manager.count, 0)
        items, batch = self.poll_until_disconnected(session)
        self.assertTrue(batch.disconnected)
        self.assertEqual(items, [])
        self.assertFalse(session.is_ready)
        self.assertTrue(session.is_closed)
        self.close_session(session)
        self.assertEqual(session.close(), ())


if __name__ == "__main__":
    unittest.main()
