
"""Loopback component tests for the TCP server."""

import socket
import threading
import time
import unittest

from queue import Queue

from common.commands import (
    ClientCommand,
    ServerMessage,
)

from common.protocol import (
    decode_message,
    encode_message,
)

from common.validators import ValidationError

from server.config import ServerConfig
from server.network.tcp_server import TCPServer


class TestTCPServer(unittest.TestCase):

    def setUp(self):

        self.errors = Queue()
        self.thread_errors = []

        # Port 0 lets the operating system select
        # an available port for each test.
        self.config = ServerConfig(
            host="127.0.0.1",
            port=0,
            max_clients=2,
        )

        self.server = TCPServer(
            self.config,
            self.handle_message,
            self.handle_error,
        )

        self.thread = threading.Thread(
            target=self.run_server,
            name="test-tcp-server",
            daemon=False,
        )

        self.addCleanup(self.stop_server)

        self.thread.start()

        self.assertTrue(
            self.server.ready.wait(timeout=5),
            "TCP server failed to start.",
        )

    # ==============================================
    # TEST HELPERS
    # ==============================================

    def run_server(self):

        try:
            self.server.serve_forever()

        except Exception as error:
            self.thread_errors.append(error)

    def handle_message(self, connection, message):

        # Test-only response handler.
        # This does not implement real authentication.
        response = encode_message(
            ServerMessage.OK,
            {
                "req_id": message.payload.get("req_id"),
                "cmd": message.command.value,
                "data": {},
            },
        )

        connection.enqueue(response)

    def handle_error(self, connection, error):

        self.errors.put(error)

    def connect_client(self):

        client = socket.create_connection(
            self.server.bound_address,
            timeout=3,
        )

        client.settimeout(3)

        self.addCleanup(client.close)

        return client

    def wait_count(self, expected):

        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:

            if self.server.manager.count == expected:
                return

            time.sleep(0.01)

        self.assertEqual(
            self.server.manager.count,
            expected,
        )

    def guest_frame(self, request_id):

        return encode_message(
            ClientCommand.GUEST,
            {
                "req_id": request_id,
                "nickname": "Nguyễn",
            },
        )

    def read_response(self, client):

        body = bytearray()

        while True:

            chunk = client.recv(1)

            if not chunk:
                self.fail("Connection closed before response.")

            if chunk == b"\n":
                break

            body.extend(chunk)

        return decode_message(
            bytes(body),
            from_client=False,
        )

    def assert_peer_closed(self, client):

        try:

            self.assertEqual(
                client.recv(1),
                b"",
            )

        except ConnectionResetError:
            pass

    def stop_server(self):

        self.server.stop()

        if self.thread.ident is not None:

            self.thread.join(timeout=12)

            self.assertFalse(
                self.thread.is_alive(),
                "TCP server did not terminate.",
            )

        self.assertEqual(self.thread_errors, [])

        self.assertEqual(
            self.server.manager.count,
            0,
        )

    # ==============================================
    # TCP01 - Start and stop
    # ==============================================

    def test_server_start_stop(self):

        host, port = self.server.bound_address

        self.assertEqual(host, "127.0.0.1")
        self.assertGreater(port, 0)

        self.assertTrue(
            self.server.manager.is_accepting
        )

        self.stop_server()

        self.assertTrue(self.server.is_stopping)

    # ==============================================
    # TCP02 - Multiple clients and FIFO
    # ==============================================

    def test_multiple_clients(self):

        first = self.connect_client()
        second = self.connect_client()

        self.wait_count(2)

        first.sendall(
            self.guest_frame("r1")
            + self.guest_frame("r2")
        )

        second.sendall(
            self.guest_frame("r3")
        )

        for expected in ("r1", "r2"):

            response = self.read_response(first)

            self.assertEqual(
                response.command,
                ServerMessage.OK,
            )

            self.assertEqual(
                response.payload["req_id"],
                expected,
            )

        response = self.read_response(second)

        self.assertEqual(
            response.payload["req_id"],
            "r3",
        )

    # ==============================================
    # TCP03 - Client capacity and slot reuse
    # ==============================================

    def test_capacity_and_reuse(self):

        first = self.connect_client()

        self.wait_count(1)

        second = self.connect_client()

        self.wait_count(2)

        rejected = self.connect_client()

        self.assert_peer_closed(rejected)

        self.assertEqual(
            self.server.manager.count,
            2,
        )

        first.shutdown(socket.SHUT_RDWR)
        first.close()

        self.wait_count(1)

        replacement = self.connect_client()

        self.wait_count(2)

        replacement.sendall(
            self.guest_frame("new")
        )

        response = self.read_response(replacement)

        self.assertEqual(
            response.payload["req_id"],
            "new",
        )

    # ==============================================
    # TCP04 - Invalid payload handling
    # ==============================================

    def test_invalid_then_valid_request(self):

        client = self.connect_client()

        client.sendall(
            b'GUEST|{"req_id":"bad"}\n'
            + self.guest_frame("valid")
        )

        error = self.errors.get(timeout=3)

        self.assertIsInstance(
            error,
            ValidationError,
        )

        response = self.read_response(client)

        self.assertEqual(
            response.payload["req_id"],
            "valid",
        )

    # ==============================================
    # TCP05 - Shutdown with active clients
    # ==============================================

    def test_shutdown_active_clients(self):

        first = self.connect_client()
        second = self.connect_client()

        self.wait_count(2)

        self.stop_server()

        self.assert_peer_closed(first)
        self.assert_peer_closed(second)

        self.assertEqual(
            self.server.manager.count,
            0,
        )

    # ==============================================
    # TCP06 - Port already in use
    # ==============================================

    def test_bind_failure(self):

        host, port = self.server.bound_address

        conflicting = TCPServer(
            ServerConfig(
                host=host,
                port=port,
                max_clients=2,
            ),
            self.handle_message,
            self.handle_error,
        )

        with self.assertRaises(OSError):

            conflicting.serve_forever()

        self.assertTrue(
            conflicting.is_stopping
        )

        self.assertFalse(
            conflicting.ready.is_set()
        )


if __name__ == "__main__":
    unittest.main()
