
"""
LTM15 - VietType Race.

UDP discovery client tests.
Author: Nguyen
"""

import socket
import threading
import unittest

from unittest.mock import patch

from common.commands import DiscoveryMessage

from common.constants import (
    MAX_UDP_DATAGRAM_BYTES,
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
)

from common.protocol import (
    decode_discovery,
    encode_discovery,
)

from client.network.udp_discovery import (
    DiscoveredServer,
    UDPDiscoveryClient,
)

from server.network.udp_discovery import (
    UDPDiscoveryServer,
)


TEST_UDP_PORT = 18015
TEST_TCP_PORT = 19015
TEST_NONCE = "test-nonce"

TEST_ADDRESS = (
    "127.0.0.1",
    TEST_UDP_PORT,
)


def here_frame(**overrides):

    payload = {
        "protocol": PROTOCOL_NAME,
        "version": PROTOCOL_VERSION,
        "nonce": TEST_NONCE,
        "server_name": "VietType Race",
        "tcp_port": TEST_TCP_PORT,
    }

    payload.update(overrides)

    return encode_discovery(
        DiscoveryMessage.HERE,
        payload,
    )


# ==================================================
# 1. RESPONSE VALIDATION TESTS
# ==================================================

class TestUDPDiscoveryClient(unittest.TestCase):

    def setUp(self):

        self.client = UDPDiscoveryClient(
            udp_port=TEST_UDP_PORT,
            broadcast_address="127.0.0.1",
            timeout=0.5,
        )

    def parse(
        self,
        datagram,
        address=TEST_ADDRESS,
    ):

        return self.client.parse_response(
            datagram,
            address,
            expected_nonce=TEST_NONCE,
        )

    # UDC01 - Build DISCOVER and parse valid HERE

    def test_valid_discovery(self):

        request = self.client.build_request(
            TEST_NONCE
        )

        message = decode_discovery(request)

        self.assertEqual(
            message.command,
            DiscoveryMessage.DISCOVER,
        )

        self.assertEqual(
            message.payload,
            {
                "protocol": PROTOCOL_NAME,
                "version": PROTOCOL_VERSION,
                "nonce": TEST_NONCE,
            },
        )

        result = self.parse(
            here_frame()
        )

        self.assertEqual(
            result,
            DiscoveredServer(
                host="127.0.0.1",
                tcp_port=TEST_TCP_PORT,
                server_name="VietType Race",
            ),
        )

        self.assertEqual(
            result.endpoint,
            ("127.0.0.1", TEST_TCP_PORT),
        )

    # UDC02 - Invalid JSON and UTF-8

    def test_invalid_encoding(self):

        for datagram in (
            b"HERE|{broken}",
            b"HERE|\xff\xfe",
        ):

            with self.subTest(
                datagram=datagram
            ):

                self.assertIsNone(
                    self.parse(datagram)
                )

    # UDC03 - Wrong command direction

    def test_unexpected_discover(self):

        request = self.client.build_request(
            TEST_NONCE
        )

        self.assertIsNone(
            self.parse(request)
        )

    # UDC04 - Invalid schema

    def test_invalid_schema(self):

        invalid_frames = (
            b'HERE|{"protocol":"VTRP"}',
            here_frame(tcp_port=0),
            here_frame(tcp_port=65536),
            here_frame(tcp_port=True),
            here_frame(server_name=""),
            here_frame(ip="192.168.1.10"),
        )

        for frame in invalid_frames:

            with self.subTest(frame=frame):

                self.assertIsNone(
                    self.parse(frame)
                )

    # UDC05 - Wrong protocol or version

    def test_incompatible_protocol(self):

        invalid_frames = (
            here_frame(protocol="OTHER"),
            here_frame(version="999.0"),
        )

        for frame in invalid_frames:

            with self.subTest(frame=frame):

                self.assertIsNone(
                    self.parse(frame)
                )

    # UDC06 - Wrong nonce

    def test_wrong_nonce(self):

        response = here_frame(
            nonce="old-request"
        )

        self.assertIsNone(
            self.parse(response)
        )

    # UDC07 - Wrong source port or address

    def test_invalid_source(self):

        addresses = (
            ("127.0.0.1", 9999),
            ("invalid", TEST_UDP_PORT),
        )

        for address in addresses:

            with self.subTest(
                address=address
            ):

                self.assertIsNone(
                    self.parse(
                        here_frame(),
                        address,
                    )
                )

    # UDC08 - Empty or oversized datagram

    def test_invalid_datagram_size(self):

        for datagram in (
            b"",
            b"x" * (
                MAX_UDP_DATAGRAM_BYTES + 1
            ),
        ):

            with self.subTest(
                size=len(datagram)
            ):

                self.assertIsNone(
                    self.parse(datagram)
                )

    # UDC09 - Invalid constructor configuration

    def test_invalid_configuration(self):

        invalid_options = (
            {"udp_port": 0},
            {"udp_port": 65536},
            {"udp_port": True},
            {"broadcast_address": "invalid"},
            {"timeout": 0},
            {"timeout": -1},
            {"timeout": True},
            {"timeout": float("inf")},
            {"timeout": float("nan")},
        )

        for options in invalid_options:

            config = {
                "udp_port": TEST_UDP_PORT,
                "broadcast_address": "127.0.0.1",
                "timeout": 0.5,
            }

            config.update(options)

            with self.subTest(
                options=options
            ):

                with self.assertRaises(ValueError):

                    UDPDiscoveryClient(
                        **config
                    )

    # UDC10 - Multiple servers and deduplication

    @patch(
        "client.network.udp_discovery."
        "secrets.token_hex",
        return_value=TEST_NONCE,
    )
    @patch(
        "client.network.udp_discovery."
        "socket.socket"
    )
    def test_collect_unique_servers(
        self,
        mock_socket,
        mock_nonce,
    ):

        sock = (
            mock_socket.return_value
            .__enter__.return_value
        )

        server_a = here_frame(
            server_name="Server A"
        )

        server_b = here_frame(
            server_name="Server B",
            tcp_port=19016,
        )

        sock.recvfrom.side_effect = [
            (
                here_frame(nonce="wrong"),
                ("192.168.1.10", TEST_UDP_PORT),
            ),
            (
                server_a,
                ("192.168.1.10", TEST_UDP_PORT),
            ),
            (
                server_a,
                ("192.168.1.10", TEST_UDP_PORT),
            ),
            (
                server_b,
                ("192.168.1.20", TEST_UDP_PORT),
            ),
            socket.timeout(),
        ]

        results = self.client.discover_once()

        self.assertEqual(
            len(results),
            2,
        )

        self.assertEqual(
            results[0].endpoint,
            ("192.168.1.10", 19015),
        )

        self.assertEqual(
            results[1].endpoint,
            ("192.168.1.20", 19016),
        )

        sock.sendto.assert_called_once()

        sock.setsockopt.assert_called_once_with(
            socket.SOL_SOCKET,
            socket.SO_BROADCAST,
            1,
        )

        mock_nonce.assert_called_once_with(16)


# ==================================================
# 2. REAL UDP SOCKET TESTS
# ==================================================

class TestUDPDiscoveryClientSocket(
    unittest.TestCase
):

    # UDC11 - No response before timeout

    def test_discovery_timeout(self):

        with socket.socket(
            socket.AF_INET,
            socket.SOCK_DGRAM,
        ) as silent_server:

            silent_server.bind(
                ("127.0.0.1", 0)
            )

            port = (
                silent_server.getsockname()[1]
            )

            client = UDPDiscoveryClient(
                udp_port=port,
                broadcast_address="127.0.0.1",
                timeout=0.2,
            )

            results = client.discover_once()

            self.assertEqual(
                results,
                (),
            )

    # UDC12 - Real UDP client and server

    def test_real_server_discovery(self):

        server = UDPDiscoveryServer(
            host="127.0.0.1",
            udp_port=0,
            tcp_port=TEST_TCP_PORT,
            server_name="VietType Race Test",
        )

        thread_errors = []

        def run_server():

            try:

                server.serve_forever()

            except Exception as error:

                thread_errors.append(error)

        thread = threading.Thread(
            target=run_server,
            name="test-discovery-server",
            daemon=False,
        )

        def stop_server():

            server.stop()

            if thread.ident is not None:

                thread.join(timeout=3)

            self.assertFalse(
                thread.is_alive(),
                "UDP server did not stop.",
            )

            self.assertEqual(
                thread_errors,
                [],
            )

        self.addCleanup(stop_server)

        thread.start()

        self.assertTrue(
            server.ready.wait(timeout=5),
            "UDP server did not start.",
        )

        self.assertIsNotNone(
            server.bound_address
        )

        client = UDPDiscoveryClient(
            udp_port=server.bound_address[1],
            broadcast_address="127.0.0.1",
            timeout=1.0,
        )

        results = client.discover_once()

        self.assertEqual(
            len(results),
            1,
        )

        self.assertEqual(
            results[0],
            DiscoveredServer(
                host="127.0.0.1",
                tcp_port=TEST_TCP_PORT,
                server_name="VietType Race Test",
            ),
        )


if __name__ == "__main__":

    unittest.main()
