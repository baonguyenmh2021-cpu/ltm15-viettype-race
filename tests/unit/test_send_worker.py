
"""Unit tests for the dedicated TCP send worker."""

import socket
import unittest

from unittest.mock import Mock, patch

from common.commands import ServerMessage
from common.protocol import encode_message

from server.network.connection import (
    Connection,
    EnqueueResult,
)

from server.network.send_worker import SendWorker


class TestSendWorker(unittest.TestCase):

    def setUp(self):

        self.server_sock, self.client_sock = (
            socket.socketpair()
        )

        self.server_sock.settimeout(2.0)
        self.client_sock.settimeout(2.0)

        self.connection = Connection(
            self.server_sock,
            ("127.0.0.1", 12345),
            queue_capacity=10,
        )

        self.worker = SendWorker(
            self.connection
        )

    def tearDown(self):

        self.connection.close(
            "Test cleanup"
        )

        self.client_sock.close()

        if self.worker.ident is not None:

            self.worker.join(timeout=3)

            self.assertFalse(
                self.worker.is_alive(),
                "Send worker did not terminate.",
            )

    # ==============================================
    # TEST HELPER
    # ==============================================

    def recv_exact(self, size):

        result = bytearray()

        while len(result) < size:

            chunk = self.client_sock.recv(
                size - len(result)
            )

            if not chunk:
                self.fail(
                    "Socket closed before receiving all bytes."
                )

            result.extend(chunk)

        return bytes(result)

    # ==============================================
    # SW01 - Single frame
    # ==============================================

    def test_send_single_frame(self):

        frame = b'PING|{"ping_id":"p1"}\n'

        self.assertIs(
            self.connection.enqueue(frame),
            EnqueueResult.ACCEPTED,
        )

        self.worker.start()

        self.assertEqual(
            self.recv_exact(len(frame)),
            frame,
        )

    # ==============================================
    # SW02 - FIFO order
    # ==============================================

    def test_send_fifo_order(self):

        frames = [
            b'PING|{"ping_id":"p1"}\n',
            b'PING|{"ping_id":"p2"}\n',
            b'PING|{"ping_id":"p3"}\n',
        ]

        for frame in frames:

            self.connection.enqueue(frame)

        expected = b"".join(frames)

        self.worker.start()

        self.assertEqual(
            self.recv_exact(len(expected)),
            expected,
        )

    def test_final_frame_preserves_fifo_and_closes_the_queue(self):
        self.assertIs(self.connection.enqueue(b"FIRST\n"), EnqueueResult.ACCEPTED)
        self.assertIs(
            self.connection.enqueue(b"FINAL\n", close_after="Client quit"),
            EnqueueResult.ACCEPTED,
        )
        self.assertIs(self.connection.enqueue(b"LATE\n"), EnqueueResult.CLOSED)

        self.worker.start()
        self.assertEqual(self.recv_exact(len(b"FIRST\nFINAL\n")), b"FIRST\nFINAL\n")
        self.assertEqual(self.client_sock.recv(1), b"")
        self.worker.join(2)
        self.assertFalse(self.worker.is_alive())
        self.assertEqual(self.connection.close_reason, "Client quit")

    def test_expired_final_send_deadline_closes_without_writing(self):
        self.connection.enqueue(b"QUEUED\n")
        with patch("server.network.connection.DEFAULT_SEND_TIMEOUT_SECONDS", 0):
            self.connection.enqueue(b"FINAL\n", close_after="Client quit")

        self.worker.start()
        self.assertEqual(self.client_sock.recv(1), b"")
        self.worker.join(2)
        self.assertFalse(self.worker.is_alive())
        self.assertEqual(self.connection.close_reason, "Final send deadline exceeded")
        self.assertTrue(self.connection.send_queue.empty())

    # ==============================================
    # SW03 - Unicode payload
    # ==============================================

    def test_send_unicode_frame(self):

        frame = encode_message(
            ServerMessage.CHAT_MESSAGE,
            {
                "content": "Xin chào Việt Nam",
            },
        )

        self.connection.enqueue(frame)

        self.worker.start()

        self.assertEqual(
            self.recv_exact(len(frame)),
            frame,
        )

    # ==============================================
    # SW04 - Idle queue shutdown
    # ==============================================

    def test_stop_when_queue_empty(self):

        self.worker.start()

        self.connection.close(
            "Server shutdown"
        )

        self.worker.join(timeout=2)

        self.assertFalse(
            self.worker.is_alive()
        )

        self.assertEqual(
            self.connection.close_reason,
            "Server shutdown",
        )

    # ==============================================
    # SW05 - Connection already closed
    # ==============================================

    def test_start_after_connection_closed(self):

        self.connection.close(
            "Already closed"
        )

        self.worker.start()

        self.worker.join(timeout=2)

        self.assertFalse(
            self.worker.is_alive()
        )

        self.assertEqual(
            self.connection.close_reason,
            "Already closed",
        )

    # ==============================================
    # SW06 - Pending frame cleanup
    # ==============================================

    def test_discard_pending_frames(self):

        self.connection.enqueue(b"FIRST\n")
        self.connection.enqueue(b"SECOND\n")

        self.connection.close()

        self.worker.start()

        self.worker.join(timeout=2)

        self.assertFalse(
            self.worker.is_alive()
        )

        self.assertTrue(
            self.connection.send_queue.empty()
        )

    # ==============================================
    # SW07 - Socket write failure
    # ==============================================

    def test_socket_send_failure(self):

        fake_socket = Mock(
            spec=socket.socket
        )

        fake_socket.sendall.side_effect = (
            OSError("Simulated write failure")
        )

        connection = Connection(
            fake_socket,
            ("127.0.0.1", 12346),
        )

        worker = SendWorker(connection)

        self.addCleanup(connection.close)

        connection.enqueue(b"FIRST\n")
        connection.enqueue(b"SECOND\n")

        worker.start()

        worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertTrue(connection.is_closed)

        self.assertEqual(
            connection.close_reason,
            "Socket send failed",
        )

        fake_socket.sendall.assert_called_once_with(
            b"FIRST\n"
        )

        fake_socket.close.assert_called_once()

        self.assertTrue(
            connection.send_queue.empty()
        )

    # ==============================================
    # SW08 - Send timeout
    # ==============================================

    def test_send_timeout(self):

        fake_socket = Mock(
            spec=socket.socket
        )

        fake_socket.sendall.side_effect = (
            socket.timeout("Simulated timeout")
        )

        connection = Connection(
            fake_socket,
            ("127.0.0.1", 12347),
        )

        worker = SendWorker(connection)

        self.addCleanup(connection.close)

        connection.enqueue(b"TEST\n")

        worker.start()

        worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertTrue(connection.is_closed)

        self.assertEqual(
            connection.close_reason,
            "Send timeout",
        )

        fake_socket.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
