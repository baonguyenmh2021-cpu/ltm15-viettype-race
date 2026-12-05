
"""
LTM15 - VietType Race.

UDP discovery server tests.
Author: Nguyen
"""

import socket
import threading
import unittest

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

from common.validators import (
    validate_discovery_payload,
)

from server.network.udp_discovery import (
    UDPDiscoveryServer,
)


def discover_frame(
    protocol=PROTOCOL_NAME,
    version=PROTOCOL_VERSION,
    nonce="test-nonce",
):

    return encode_discovery(
        DiscoveryMessage.DISCOVER,
        {
            "protocol": protocol,
            "version": version,
            "nonce": nonce,
        },
    )


# ==================================================
# 1. DATAGRAM PROCESSING TESTS
# ==================================================

class TestUDPDiscoveryResponse(unittest.TestCase):

    def setUp(self):

        self.server = UDPDiscoveryServer(
            host="127.0.0.1",
            udp_port=0,
            tcp_port=19015,
            server_name="VietType Race",
        )

    # UDP01 - Valid DISCOVER

    def test_valid_discover(self):

        response = self.server.build_response(
            discover_frame()
        )

        self.assertIsNotNone(response)

        message = decode_discovery(response)

        self.assertEqual(
            message.command,
            DiscoveryMessage.HERE,
        )

        validate_discovery_payload(
            message.command,
            message.payload,
        )

        self.assertEqual(
            message.payload,
            {
                "protocol": PROTOCOL_NAME,
                "version": PROTOCOL_VERSION,
                "nonce": "test-nonce",
                "server_name": "VietType Race",
                "tcp_port": 19015,
            },
        )

        self.assertLessEqual(
            len(response),
            MAX_UDP_DATAGRAM_BYTES,
        )

        self.assertFalse(
            response.endswith(b"\n")
        )

    # UDP02 - Wrong protocol

    def test_wrong_protocol(self):

        response = self.server.build_response(
            discover_frame(
                protocol="OTHER"
            )
        )

        self.assertIsNone(response)

    # UDP03 - Wrong version

    def test_wrong_version(self):

        response = self.server.build_response(
            discover_frame(
                version="999.0"
            )
        )

        self.assertIsNone(response)

    # UDP04 - Invalid JSON

    def test_invalid_json(self):

        self.assertIsNone(
            self.server.build_response(
                b"DISCOVER|{broken}"
            )
        )

    # UDP05 - Invalid UTF-8

    def test_invalid_utf8(self):

        self.assertIsNone(
            self.server.build_response(
                b"DISCOVER|\xff\xfe"
            )
        )

    # UDP06 - Missing fields

    def test_invalid_schema(self):

        self.assertIsNone(
            self.server.build_response(
                b'DISCOVER|{"protocol":"VTRP"}'
            )
        )

    # UDP07 - Unexpected HERE request

    def test_unexpected_here(self):

        frame = encode_discovery(
            DiscoveryMessage.HERE,
            {
                "protocol": PROTOCOL_NAME,
                "version": PROTOCOL_VERSION,
                "nonce": "test",
                "server_name": "Other Server",
                "tcp_port": 19015,
            },
        )

        self.assertIsNone(
            self.server.build_response(frame)
        )

    # UDP08 - Invalid datagram size

    def test_invalid_datagram_size(self):

        for data in (
            b"",
            b"x" * (
                MAX_UDP_DATAGRAM_BYTES + 1
            ),
        ):

            with self.subTest(
                size=len(data)
            ):

                self.assertIsNone(
                    self.server.build_response(
                        data
                    )
                )

    # UDP09 - Invalid configuration

    def test_invalid_configuration(self):

        invalid_options = (
            {"host": "invalid"},
            {"udp_port": -1},
            {"udp_port": 65536},
            {"udp_port": True},
            {"tcp_port": 0},
            {"tcp_port": 65536},
            {"server_name": ""},
        )

        for options in invalid_options:

            config = {
                "host": "127.0.0.1",
                "udp_port": 0,
                "tcp_port": 19015,
                "server_name": "VietType Race",
            }

            config.update(options)

            with self.subTest(
                options=options
            ):

                with self.assertRaises(ValueError):

                    UDPDiscoveryServer(
                        **config
                    )


# ==================================================
# 2. REAL UDP SOCKET TESTS
# ==================================================

class TestUDPDiscoverySocket(unittest.TestCase):

    def setUp(self):

        self.server = UDPDiscoveryServer(
            host="127.0.0.1",
            udp_port=0,
            tcp_port=19015,
            server_name="VietType Race",
        )

        self.thread_errors = []

        self.thread = threading.Thread(
            target=self.run_server,
            name="test-udp-discovery",
            daemon=False,
        )

        self.addCleanup(
            self.stop_server
        )

        self.thread.start()

        self.assertTrue(
            self.server.ready.wait(
                timeout=5
            ),
            "UDP server did not start.",
        )

    def run_server(self):

        try:

            self.server.serve_forever()

        except Exception as error:

            self.thread_errors.append(
                error
            )

    def stop_server(self):

        self.server.stop()

        if self.thread.ident is not None:

            self.thread.join(
                timeout=3
            )

            self.assertFalse(
                self.thread.is_alive(),
                "UDP server did not stop.",
            )

        self.assertEqual(
            self.thread_errors,
            [],
        )

    def create_client(self):

        client = socket.socket(
            socket.AF_INET,
            socket.SOCK_DGRAM,
        )

        self.addCleanup(client.close)

        client.bind(
            ("127.0.0.1", 0)
        )

        client.settimeout(3)

        return client

    # UDP10 - Real UDP request / response

    def test_udp_unicast_response(self):

        client = self.create_client()

        client.sendto(
            discover_frame(
                nonce="socket-test"
            ),
            self.server.bound_address,
        )

        data, address = client.recvfrom(
            MAX_UDP_DATAGRAM_BYTES + 1
        )

        message = decode_discovery(data)

        self.assertEqual(
            address,
            self.server.bound_address,
        )

        self.assertEqual(
            message.command,
            DiscoveryMessage.HERE,
        )

        self.assertEqual(
            message.payload["nonce"],
            "socket-test",
        )

        self.assertEqual(
            message.payload["tcp_port"],
            19015,
        )

    # UDP11 - Invalid packets do not stop server

    def test_invalid_then_valid(self):

        client = self.create_client()

        client.sendto(
            b"x" * (
                MAX_UDP_DATAGRAM_BYTES + 1
            ),
            self.server.bound_address,
        )

        client.sendto(
            b"DISCOVER|{broken}",
            self.server.bound_address,
        )

        client.settimeout(0.3)

        with self.assertRaises(
            socket.timeout
        ):

            client.recvfrom(
                MAX_UDP_DATAGRAM_BYTES + 1
            )

        client.settimeout(3)

        client.sendto(
            discover_frame(
                nonce="recovery"
            ),
            self.server.bound_address,
        )

        data, _ = client.recvfrom(
            MAX_UDP_DATAGRAM_BYTES + 1
        )

        message = decode_discovery(data)

        self.assertEqual(
            message.command,
            DiscoveryMessage.HERE,
        )

        self.assertEqual(
            message.payload["nonce"],
            "recovery",
        )

        self.assertTrue(
            self.thread.is_alive()
        )

    # UDP12 - Server shutdown

    def test_server_shutdown(self):

        self.stop_server()

        self.assertTrue(
            self.server.is_stopping
        )

        self.assertFalse(
            self.thread.is_alive()
        )

        with self.assertRaises(RuntimeError):

            self.server.serve_forever()


if __name__ == "__main__":

    unittest.main()
