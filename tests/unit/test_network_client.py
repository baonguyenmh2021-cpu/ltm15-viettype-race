
"""
LTM15 - VietType Race.

TCP network client foundation tests.
Author: Nguyen
"""

import socket
import unittest

from unittest.mock import patch

from common.constants import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_SEND_TIMEOUT_SECONDS,
)

from client.network.network_client import (
    NetworkClient,
    TransportState,
)


# ==================================================
# 1. CONFIGURATION AND STATE TESTS
# ==================================================

class TestNetworkClient(unittest.TestCase):

    # NC01 - Valid endpoint

    def test_valid_endpoint(self):

        client = NetworkClient(
            host="127.0.0.1",
            port=19015,
        )

        self.addCleanup(client.close)

        self.assertEqual(
            client.endpoint,
            ("127.0.0.1", 19015),
        )

        self.assertEqual(
            client.connect_timeout,
            DEFAULT_CONNECT_TIMEOUT_SECONDS,
        )

        self.assertEqual(
            client.io_timeout,
            DEFAULT_SEND_TIMEOUT_SECONDS,
        )

    # NC02 - Invalid endpoint configuration

    def test_invalid_endpoint(self):

        cases = (
            ("invalid", 19015),
            ("999.168.1.1", 19015),
            ("0.0.0.0", 19015),
            ("255.255.255.255", 19015),
            ("224.0.0.1", 19015),
            ("127.0.0.1", 0),
            ("127.0.0.1", -1),
            ("127.0.0.1", 65536),
            ("127.0.0.1", True),
            ("127.0.0.1", "19015"),
        )

        for host, port in cases:

            with self.subTest(
                host=host,
                port=port,
            ):

                with self.assertRaises(ValueError):

                    NetworkClient(
                        host=host,
                        port=port,
                    )

    # NC03 - Invalid timeout configuration

    def test_invalid_timeouts(self):

        invalid_values = (
            0,
            -1,
            True,
            float("inf"),
            float("nan"),
            "5",
        )

        for field in (
            "connect_timeout",
            "io_timeout",
        ):

            for value in invalid_values:

                with self.subTest(
                    field=field,
                    value=value,
                ):

                    with self.assertRaises(
                        ValueError
                    ):

                        NetworkClient(
                            host="127.0.0.1",
                            port=19015,
                            **{field: value},
                        )

    # NC04 - Initial state and idempotent close

    def test_initial_and_closed_state(self):

        client = NetworkClient(
            "127.0.0.1",
            19015,
        )

        self.assertEqual(
            client.state,
            TransportState.NEW,
        )

        self.assertFalse(
            client.is_connected
        )

        self.assertFalse(
            client.is_closed
        )

        with self.assertRaises(RuntimeError):

            client.get_socket()

        self.assertTrue(
            client.close()
        )

        self.assertFalse(
            client.close()
        )

        self.assertEqual(
            client.state,
            TransportState.CLOSED,
        )

        self.assertTrue(
            client.is_closed
        )

        with self.assertRaises(RuntimeError):

            client.connect()

        with self.assertRaises(RuntimeError):

            client.get_socket()


# ==================================================
# 2. REAL TCP SOCKET TESTS
# ==================================================

class TestNetworkClientSocket(
    unittest.TestCase
):

    def setUp(self):

        self.listener = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        self.addCleanup(
            self.listener.close
        )

        self.listener.bind(
            ("127.0.0.1", 0)
        )

        self.listener.listen()

        self.listener.settimeout(3)

        host, port = (
            self.listener.getsockname()
        )

        self.client = NetworkClient(
            host=host,
            port=port,
            connect_timeout=2.0,
            io_timeout=1.5,
        )

        self.addCleanup(
            self.client.close
        )

    def connect_peer(self):

        self.client.connect()

        peer, _ = self.listener.accept()

        self.addCleanup(peer.close)

        peer.settimeout(3)

        return peer

    # NC05 - Connect to a real TCP listener

    def test_connect_loopback(self):

        peer = self.connect_peer()

        self.assertTrue(
            self.client.is_connected
        )

        self.assertEqual(
            self.client.state,
            TransportState.OPEN,
        )

        connected_socket = (
            self.client.get_socket()
        )

        self.assertEqual(
            connected_socket.getpeername(),
            self.client.endpoint,
        )

        self.assertEqual(
            connected_socket.gettimeout(),
            1.5,
        )

        self.assertEqual(
            connected_socket.getsockname(),
            peer.getpeername(),
        )

    # NC06 - Close releases socket resources

    def test_close_releases_peer(self):

        peer = self.connect_peer()

        connected_socket = (
            self.client.get_socket()
        )

        self.assertTrue(
            self.client.close()
        )

        self.assertTrue(
            self.client.is_closed
        )

        self.assertFalse(
            self.client.is_connected
        )

        self.assertEqual(
            connected_socket.fileno(),
            -1,
        )

        self.assertEqual(
            peer.recv(1),
            b"",
        )

        self.assertFalse(
            self.client.close()
        )

    # NC07 - Prevent duplicate connection

    def test_duplicate_connect(self):

        self.connect_peer()

        original = self.client.get_socket()

        with self.assertRaises(RuntimeError):

            self.client.connect()

        self.assertTrue(
            self.client.is_connected
        )

        self.assertIs(
            self.client.get_socket(),
            original,
        )


# ==================================================
# 3. FAILURE AND CANCELLATION TESTS
# ==================================================

class TestNetworkClientFailure(
    unittest.TestCase
):

    # NC08 - Connection refused or timed out

    @patch(
        "client.network.network_client."
        "socket.socket"
    )
    def test_connect_failure(
        self,
        mock_socket,
    ):

        for error in (
            ConnectionRefusedError(
                "Connection refused"
            ),
            TimeoutError(
                "Connection timed out"
            ),
        ):

            with self.subTest(
                error=type(error).__name__
            ):

                mock_socket.reset_mock()

                sock = mock_socket.return_value

                sock.connect.side_effect = error

                sock.shutdown.side_effect = OSError(
                    "Socket not connected"
                )

                client = NetworkClient(
                    "127.0.0.1",
                    19015,
                )

                with self.assertRaises(type(error)):

                    client.connect()

                self.assertEqual(
                    client.state,
                    TransportState.CLOSED,
                )

                sock.close.assert_called_once()

                with self.assertRaises(RuntimeError):

                    client.get_socket()

    # NC09 - Failure while configuring I/O timeout

    @patch(
        "client.network.network_client."
        "socket.socket"
    )
    def test_io_timeout_failure(
        self,
        mock_socket,
    ):

        sock = mock_socket.return_value

        sock.settimeout.side_effect = [
            None,
            OSError("Cannot configure timeout"),
        ]

        client = NetworkClient(
            "127.0.0.1",
            19015,
        )

        with self.assertRaises(OSError):

            client.connect()

        sock.connect.assert_called_once_with(
            ("127.0.0.1", 19015)
        )

        sock.close.assert_called_once()

        self.assertTrue(
            client.is_closed
        )

    # NC10 - Close during connection attempt

    @patch(
        "client.network.network_client."
        "socket.socket"
    )
    def test_close_during_connect(
        self,
        mock_socket,
    ):

        sock = mock_socket.return_value

        client = NetworkClient(
            "127.0.0.1",
            19015,
        )

        def simulate_cancellation(address):

            self.assertEqual(
                client.state,
                TransportState.CONNECTING,
            )

            self.assertTrue(
                client.close()
            )

        sock.connect.side_effect = (
            simulate_cancellation
        )

        with self.assertRaises(
            ConnectionAbortedError
        ):

            client.connect()

        self.assertTrue(
            client.is_closed
        )

        self.assertFalse(
            client.is_connected
        )

        sock.close.assert_called_once()

        with self.assertRaises(RuntimeError):

            client.get_socket()


if __name__ == "__main__":

    unittest.main()
