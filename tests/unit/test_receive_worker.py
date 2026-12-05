
"""Unit tests for the dedicated TCP receive worker."""

import socket
import unittest

from unittest.mock import Mock

from common.commands import ClientCommand
from common.constants import MAX_TCP_FRAME_BYTES

from common.protocol import (
    LineTooLong,
    ProtocolError,
    encode_message,
)

from common.validators import ValidationError

from server.network.connection import Connection
from server.network.receive_worker import ReceiveWorker


class TestReceiveWorker(unittest.TestCase):

    def setUp(self):

        self.server_sock, self.client_sock = (
            socket.socketpair()
        )

        self.server_sock.settimeout(0.2)
        self.client_sock.settimeout(2.0)

        self.connection = Connection(
            self.server_sock,
            ("127.0.0.1", 12345),
        )

        self.messages = []
        self.errors = []

        self.worker = ReceiveWorker(
            self.connection,
            self.handle_message,
            self.handle_error,
        )

    def tearDown(self):

        self.connection.close("Test cleanup")
        self.client_sock.close()

        if self.worker.ident is not None:

            self.worker.join(timeout=3)

            self.assertFalse(
                self.worker.is_alive()
            )

    # ==============================================
    # TEST HELPERS
    # ==============================================

    def handle_message(self, connection, message):

        self.messages.append(message)

    def handle_error(self, connection, error):

        self.errors.append(error)

    def guest_frame(self, nickname="Nguyen"):

        return encode_message(
            ClientCommand.GUEST,
            {
                "req_id": "r1",
                "nickname": nickname,
            },
        )

    def run_with_data(self, data):

        self.worker.start()

        self.client_sock.sendall(data)

        self.client_sock.shutdown(
            socket.SHUT_WR
        )

        self.worker.join(timeout=3)

        self.assertFalse(
            self.worker.is_alive()
        )

    def run_mock_receiver(
        self,
        chunks,
        on_message=None,
    ):

        fake_socket = Mock(spec=socket.socket)

        fake_socket.recv.side_effect = chunks

        connection = Connection(
            fake_socket,
            ("127.0.0.1", 12346),
        )

        worker = ReceiveWorker(
            connection,
            on_message or self.handle_message,
            self.handle_error,
        )

        self.addCleanup(connection.close)

        worker.start()
        worker.join(timeout=3)

        self.assertFalse(worker.is_alive())

        return connection, fake_socket

    # ==============================================
    # RW01 - Single message
    # ==============================================

    def test_receive_single_message(self):

        self.run_with_data(
            self.guest_frame()
        )

        self.assertEqual(len(self.messages), 1)

        self.assertEqual(
            self.messages[0].command,
            ClientCommand.GUEST,
        )

        self.assertEqual(
            self.messages[0].payload["nickname"],
            "Nguyen",
        )

        self.assertEqual(self.errors, [])

    # ==============================================
    # RW02 - Fragmented UTF-8 message
    # ==============================================

    def test_fragmented_utf8_message(self):

        frame = self.guest_frame(
            "Nguyễn"
        )

        # Deliver each byte separately to force
        # fragmentation inside UTF-8 characters.
        chunks = [
            bytes([value])
            for value in frame
        ]

        chunks.append(b"")

        self.run_mock_receiver(chunks)

        self.assertEqual(len(self.messages), 1)

        self.assertEqual(
            self.messages[0].payload["nickname"],
            "Nguyễn",
        )

        self.assertEqual(self.errors, [])

    # ==============================================
    # RW03 - Multiple messages in one chunk
    # ==============================================

    def test_multiple_messages(self):

        first = self.guest_frame("Nguyen")
        second = self.guest_frame("Hang")

        self.run_mock_receiver([
            first + second,
            b"",
        ])

        self.assertEqual(
            [
                item.payload["nickname"]
                for item in self.messages
            ],
            ["Nguyen", "Hang"],
        )

    # ==============================================
    # RW04 - Invalid protocol frame
    # ==============================================

    def test_invalid_json_then_valid_message(self):

        invalid = b"GUEST|{broken}\n"

        self.run_with_data(
            invalid + self.guest_frame()
        )

        self.assertEqual(len(self.errors), 1)

        self.assertIsInstance(
            self.errors[0],
            ProtocolError,
        )

        self.assertEqual(len(self.messages), 1)

    # ==============================================
    # RW05 - Invalid request schema
    # ==============================================

    def test_invalid_payload_then_valid_message(self):

        invalid = b'GUEST|{"req_id":"r1"}\n'

        self.run_with_data(
            invalid + self.guest_frame()
        )

        self.assertEqual(len(self.errors), 1)

        self.assertIsInstance(
            self.errors[0],
            ValidationError,
        )

        self.assertEqual(len(self.messages), 1)

    # ==============================================
    # RW06 - Oversized frame
    # ==============================================

    def test_oversized_frame(self):

        data = b"x" * (
            MAX_TCP_FRAME_BYTES + 1
        )

        chunks = [
            data[index:index + 4096]
            for index in range(
                0, len(data), 4096
            )
        ]

        chunks.append(b"")

        connection, _ = (
            self.run_mock_receiver(chunks)
        )

        self.assertTrue(connection.is_closed)

        self.assertEqual(
            connection.close_reason,
            "TCP frame too large",
        )

        self.assertEqual(len(self.errors), 1)

        self.assertIsInstance(
            self.errors[0],
            LineTooLong,
        )

        self.assertEqual(self.messages, [])

    # ==============================================
    # RW07 - Preserve valid frame before oversized
    # ==============================================

    def test_valid_before_oversized(self):

        data = (
            self.guest_frame()
            + b"x" * (MAX_TCP_FRAME_BYTES + 1)
            + b"\n"
        )

        chunks = [
            data[index:index + 4096]
            for index in range(
                0, len(data), 4096
            )
        ]

        chunks.append(b"")

        connection, _ = (
            self.run_mock_receiver(chunks)
        )

        self.assertEqual(len(self.messages), 1)
        self.assertEqual(len(self.errors), 1)
        self.assertTrue(connection.is_closed)

    # ==============================================
    # RW08 - Incomplete frame at EOF
    # ==============================================

    def test_incomplete_frame_at_eof(self):

        self.run_with_data(
            b'GUEST|{"req_id":"r1"'
        )

        self.assertTrue(
            self.connection.is_closed
        )

        self.assertTrue(
            self.connection.frame_buffer.closed
        )

        self.assertEqual(
            self.connection.frame_buffer.pending_bytes,
            0,
        )

        self.assertEqual(
            self.connection.close_reason,
            "Incomplete TCP frame at EOF",
        )

        self.assertEqual(self.messages, [])

    # ==============================================
    # RW09 - Receive timeout
    # ==============================================

    def test_receive_timeout_then_message(self):

        connection, _ = (
            self.run_mock_receiver([
                socket.timeout("Simulated timeout"),
                self.guest_frame(),
                b"",
            ])
        )

        self.assertEqual(len(self.messages), 1)

        self.assertEqual(
            connection.close_reason,
            "Peer disconnected",
        )

        self.assertEqual(self.errors, [])

    # ==============================================
    # RW10 - Receive failure
    # ==============================================

    def test_socket_receive_failure(self):

        connection, fake_socket = (
            self.run_mock_receiver([
                OSError("Simulated receive failure"),
            ])
        )

        self.assertTrue(connection.is_closed)

        self.assertEqual(
            connection.close_reason,
            "Socket receive failed",
        )

        fake_socket.close.assert_called_once()

    # ==============================================
    # RW11 - Callback closes connection
    # ==============================================

    def test_stop_after_callback_closes(self):

        def handle_and_close(connection, message):

            self.messages.append(message)

            connection.close(
                "Application requested closure"
            )

        connection, _ = (
            self.run_mock_receiver(
                [
                    self.guest_frame("First")
                    + self.guest_frame("Second"),
                    b"",
                ],
                on_message=handle_and_close,
            )
        )

        self.assertEqual(len(self.messages), 1)

        self.assertEqual(
            connection.close_reason,
            "Application requested closure",
        )

    # ==============================================
    # RW12 - Unexpected callback failure
    # ==============================================

    def test_callback_failure(self):

        handler = Mock(
            side_effect=RuntimeError(
                "Simulated application error"
            )
        )

        connection, _ = (
            self.run_mock_receiver(
                [
                    self.guest_frame(),
                    b"",
                ],
                on_message=handler,
            )
        )

        self.assertTrue(connection.is_closed)

        self.assertEqual(
            connection.close_reason,
            "Unexpected receive worker error",
        )

        handler.assert_called_once()

    # ==============================================
    # RW13 - External connection shutdown
    # ==============================================

    def test_external_shutdown(self):

        self.worker.start()

        self.connection.close(
            "Server shutdown"
        )

        self.worker.join(timeout=3)

        self.assertFalse(
            self.worker.is_alive()
        )

        self.assertEqual(
            self.connection.close_reason,
            "Server shutdown",
        )

        self.assertTrue(
            self.connection.frame_buffer.closed
        )


if __name__ == "__main__":
    unittest.main()
