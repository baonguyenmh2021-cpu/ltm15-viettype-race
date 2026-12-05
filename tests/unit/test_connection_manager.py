
"""Unit tests for TCP connection management."""

import socket
import threading
import unittest

from concurrent.futures import ThreadPoolExecutor

from server.network.connection import Connection

from server.network.connection_manager import (
    AdmissionResult,
    ConnectionManager,
)


class TestConnectionManager(unittest.TestCase):

    def setUp(self):

        self.manager = ConnectionManager(
            max_clients=2
        )

    def make_connection(self):

        server_sock, client_sock = (
            socket.socketpair()
        )

        self.addCleanup(client_sock.close)
        self.addCleanup(server_sock.close)

        connection = Connection(
            server_sock,
            ("127.0.0.1", 12345),
        )

        self.addCleanup(
            connection.close,
            "Test cleanup",
        )

        return connection

    # CM01 - Initial state

    def test_initial_state(self):

        self.assertEqual(self.manager.count, 0)
        self.assertEqual(self.manager.max_clients, 2)
        self.assertFalse(self.manager.is_full)
        self.assertTrue(self.manager.is_accepting)
        self.assertEqual(self.manager.snapshot(), ())

    # CM02 - Registration and lookup

    def test_register_and_get(self):

        connection = self.make_connection()

        self.assertIs(
            self.manager.register(connection),
            AdmissionResult.ACCEPTED,
        )

        self.assertEqual(self.manager.count, 1)

        self.assertIs(
            self.manager.get(
                connection.connection_id
            ),
            connection,
        )

        self.assertIsNone(
            self.manager.get("UNKNOWN")
        )

    # CM03 - Duplicate registration

    def test_duplicate_registration(self):

        connection = self.make_connection()

        self.manager.register(connection)

        self.assertIs(
            self.manager.register(connection),
            AdmissionResult.DUPLICATE,
        )

        self.assertEqual(self.manager.count, 1)

    # CM04 - Capacity and reuse

    def test_capacity_limit(self):

        first = self.make_connection()
        second = self.make_connection()
        third = self.make_connection()

        self.assertIs(
            self.manager.register(first),
            AdmissionResult.ACCEPTED,
        )

        self.assertIs(
            self.manager.register(second),
            AdmissionResult.ACCEPTED,
        )

        self.assertTrue(self.manager.is_full)

        self.assertIs(
            self.manager.register(third),
            AdmissionResult.FULL,
        )

        self.assertEqual(self.manager.count, 2)

        first.close("Test disconnect")

        self.manager.remove(
            first.connection_id
        )

        self.assertFalse(self.manager.is_full)

        self.assertIs(
            self.manager.register(third),
            AdmissionResult.ACCEPTED,
        )

        self.assertEqual(self.manager.count, 2)

    # CM05 - Reject closed connection

    def test_reject_closed_connection(self):

        connection = self.make_connection()

        connection.close()

        self.assertIs(
            self.manager.register(connection),
            AdmissionResult.CLOSED,
        )

        self.assertEqual(self.manager.count, 0)

    # CM06 - Safe and idempotent removal

    def test_remove_connection(self):

        connection = self.make_connection()

        self.manager.register(connection)

        with self.assertRaises(RuntimeError):

            self.manager.remove(
                connection.connection_id
            )

        connection.close()

        self.assertIs(
            self.manager.remove(
                connection.connection_id
            ),
            connection,
        )

        self.assertIsNone(
            self.manager.remove(
                connection.connection_id
            )
        )

        self.assertEqual(self.manager.count, 0)

    # CM07 - Stable registry snapshot

    def test_snapshot(self):

        first = self.make_connection()
        second = self.make_connection()

        self.manager.register(first)

        snapshot = self.manager.snapshot()

        self.manager.register(second)

        self.assertEqual(
            snapshot,
            (first,),
        )

        self.assertEqual(
            self.manager.snapshot(),
            (first, second),
        )

    # CM08 - Concurrent admission

    def test_concurrent_admission(self):

        manager = ConnectionManager(
            max_clients=5
        )

        connections = [
            self.make_connection()
            for _ in range(12)
        ]

        barrier = threading.Barrier(12)

        def register(connection):

            barrier.wait(timeout=5)

            return manager.register(
                connection
            )

        with ThreadPoolExecutor(
            max_workers=12
        ) as executor:

            results = list(
                executor.map(
                    register,
                    connections,
                )
            )

        self.assertEqual(
            results.count(
                AdmissionResult.ACCEPTED
            ),
            5,
        )

        self.assertEqual(
            results.count(
                AdmissionResult.FULL
            ),
            7,
        )

        self.assertEqual(manager.count, 5)
        self.assertTrue(manager.is_full)

    # CM09 - Server shutdown

    def test_close_all(self):

        first = self.make_connection()
        second = self.make_connection()
        third = self.make_connection()

        self.manager.register(first)
        self.manager.register(second)

        closed_count = self.manager.close_all(
            "Server shutdown"
        )

        self.assertEqual(closed_count, 2)

        self.assertTrue(first.is_closed)
        self.assertTrue(second.is_closed)

        self.assertEqual(
            first.close_reason,
            "Server shutdown",
        )

        self.assertFalse(
            self.manager.is_accepting
        )

        self.assertIs(
            self.manager.register(third),
            AdmissionResult.STOPPING,
        )

        self.assertEqual(
            self.manager.close_all(),
            0,
        )

        self.manager.remove(
            first.connection_id
        )

        self.manager.remove(
            second.connection_id
        )

        self.assertEqual(self.manager.count, 0)

    # CM10 - Invalid configuration

    def test_invalid_max_clients(self):

        for value in (0, -1, True, 1.5, "50"):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    ConnectionManager(
                        max_clients=value
                    )


if __name__ == "__main__":
    unittest.main()
