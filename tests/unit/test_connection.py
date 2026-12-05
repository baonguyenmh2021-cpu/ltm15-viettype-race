
"""Unit tests for TCP connection resources."""

import socket
import threading
import unittest

from concurrent.futures import ThreadPoolExecutor

from server.network.connection import (
    Connection,
    EnqueueResult,
)


class TestConnection(unittest.TestCase):

    def setUp(self):

        self.server_sock, self.client_sock = (
            socket.socketpair()
        )

        self.connection = Connection(
            self.server_sock,
            ("127.0.0.1", 12345),
            queue_capacity=2,
        )

    def tearDown(self):

        self.connection.close("Test cleanup")
        self.client_sock.close()

    def test_initial_state(self):

        self.assertFalse(self.connection.is_closed)
        self.assertIsNone(self.connection.close_reason)
        self.assertEqual(
            self.connection.frame_buffer.pending_bytes,
            0,
        )

    def test_connection_identity(self):

        other = Connection(
            self.client_sock,
            ("127.0.0.1", 12346),
        )

        self.assertNotEqual(
            self.connection.connection_id,
            other.connection_id,
        )

        other.close()

    def test_enqueue_fifo(self):

        self.assertIs(
            self.connection.enqueue(b"FIRST\n"),
            EnqueueResult.ACCEPTED,
        )

        self.assertIs(
            self.connection.enqueue(b"SECOND\n"),
            EnqueueResult.ACCEPTED,
        )

        self.assertEqual(
            self.connection.send_queue.get_nowait(),
            b"FIRST\n",
        )

        self.assertEqual(
            self.connection.send_queue.get_nowait(),
            b"SECOND\n",
        )

    def test_queue_full(self):

        self.connection.enqueue(b"FIRST\n")
        self.connection.enqueue(b"SECOND\n")

        self.assertIs(
            self.connection.enqueue(b"THIRD\n"),
            EnqueueResult.FULL,
        )

        self.assertEqual(
            self.connection.send_queue.qsize(),
            2,
        )

    def test_close_idempotent(self):

        self.assertTrue(
            self.connection.close("First reason")
        )

        self.assertFalse(
            self.connection.close("Second reason")
        )

        self.assertEqual(
            self.connection.close_reason,
            "First reason",
        )

        self.assertEqual(
            self.server_sock.fileno(),
            -1,
        )

    def test_enqueue_after_close(self):

        self.connection.close()

        self.assertIs(
            self.connection.enqueue(b"TEST\n"),
            EnqueueResult.CLOSED,
        )

    def test_concurrent_close(self):

        barrier = threading.Barrier(10)

        def close_connection(index):

            barrier.wait(timeout=5)

            return self.connection.close(
                f"Worker {index}"
            )

        with ThreadPoolExecutor(
            max_workers=10
        ) as executor:

            results = list(
                executor.map(
                    close_connection,
                    range(10),
                )
            )

        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 9)
        self.assertTrue(self.connection.is_closed)

    def test_invalid_queue_capacity(self):

        for capacity in (0, -1, True):

            with self.subTest(capacity=capacity):

                with self.assertRaises(ValueError):

                    Connection(
                        self.server_sock,
                        ("127.0.0.1", 12345),
                        queue_capacity=capacity,
                    )


if __name__ == "__main__":
    unittest.main()
