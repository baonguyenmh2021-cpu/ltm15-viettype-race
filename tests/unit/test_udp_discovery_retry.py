
"""
LTM15 - VietType Race.

UDP retry and manual endpoint tests.
Author: Nguyen
"""

import unittest

from unittest.mock import patch

from common.constants import (
    DISCOVERY_MAX_ATTEMPTS,
)

from client.network.udp_discovery import (
    DiscoveredServer,
    UDPDiscoveryClient,
    parse_manual_endpoint,
)


# ==================================================
# 1. UDP DISCOVERY RETRY TESTS
# ==================================================

class TestUDPDiscoveryRetry(unittest.TestCase):

    def setUp(self):

        self.client = UDPDiscoveryClient(
            udp_port=18015,
            broadcast_address="127.0.0.1",
            timeout=0.2,
        )

        self.server = DiscoveredServer(
            host="127.0.0.1",
            tcp_port=19015,
            server_name="VietType Race",
        )

    # UDR01 - Success on first attempt

    def test_first_attempt_success(self):

        with patch.object(
            self.client,
            "discover_once",
            return_value=(self.server,),
        ) as mock_discover:

            results = self.client.discover()

        self.assertEqual(
            results,
            (self.server,),
        )

        mock_discover.assert_called_once()

    # UDR02 - First packet lost

    def test_retry_after_first_timeout(self):

        with patch.object(
            self.client,
            "discover_once",
            side_effect=[
                (),
                (self.server,),
            ],
        ) as mock_discover:

            results = self.client.discover()

        self.assertEqual(
            results,
            (self.server,),
        )

        self.assertEqual(
            mock_discover.call_count,
            2,
        )

    # UDR03 - Success on last attempt

    def test_last_attempt_success(self):

        attempts = (
            [()] * (DISCOVERY_MAX_ATTEMPTS - 1)
            + [(self.server,)]
        )

        with patch.object(
            self.client,
            "discover_once",
            side_effect=attempts,
        ) as mock_discover:

            results = self.client.discover()

        self.assertEqual(
            results,
            (self.server,),
        )

        self.assertEqual(
            mock_discover.call_count,
            DISCOVERY_MAX_ATTEMPTS,
        )

    # UDR04 - All attempts time out

    def test_all_attempts_timeout(self):

        with patch.object(
            self.client,
            "discover_once",
            return_value=(),
        ) as mock_discover:

            results = self.client.discover()

        self.assertEqual(
            results,
            (),
        )

        self.assertEqual(
            mock_discover.call_count,
            4,
        )

    # UDR05 - Socket errors are not hidden

    def test_socket_error_propagated(self):

        with patch.object(
            self.client,
            "discover_once",
            side_effect=OSError(
                "Simulated network error"
            ),
        ) as mock_discover:

            with self.assertRaises(OSError):

                self.client.discover()

        mock_discover.assert_called_once()


# ==================================================
# 2. MANUAL CONNECTION TESTS
# ==================================================

class TestManualEndpoint(unittest.TestCase):

    # UDR06 - Valid IPv4 endpoints

    def test_valid_endpoints(self):

        cases = (
            (
                "127.0.0.1",
                "19015",
                ("127.0.0.1", 19015),
            ),
            (
                "192.168.1.10",
                "9015",
                ("192.168.1.10", 9015),
            ),
            (
                "100.100.20.30",
                "19015",
                ("100.100.20.30", 19015),
            ),
            (
                " 192.168.1.10 ",
                " 9015 ",
                ("192.168.1.10", 9015),
            ),
            (
                "127.0.0.1",
                "1",
                ("127.0.0.1", 1),
            ),
            (
                "127.0.0.1",
                "65535",
                ("127.0.0.1", 65535),
            ),
        )

        for host, port, expected in cases:

            with self.subTest(
                host=host,
                port=port,
            ):

                self.assertEqual(
                    parse_manual_endpoint(
                        host,
                        port,
                    ),
                    expected,
                )

    # UDR07 - Invalid destination addresses

    def test_invalid_addresses(self):

        addresses = (
            "",
            "invalid",
            "localhost",
            "999.168.1.1",
            "192.168.1",
            "192.168.001.1",
            "::1",
            "0.0.0.0",
            "255.255.255.255",
            "224.0.0.1",
            None,
            123,
        )

        for host in addresses:

            with self.subTest(host=host):

                with self.assertRaises(
                    ValueError
                ):

                    parse_manual_endpoint(
                        host,
                        "19015",
                    )

    # UDR08 - Invalid TCP ports

    def test_invalid_ports(self):

        ports = (
            "",
            "0",
            "-1",
            "+19015",
            "65536",
            "999999",
            "abc",
            "19.5",
            "19 015",
            "１９０１５",
            None,
            True,
            19015,
        )

        for port in ports:

            with self.subTest(port=port):

                with self.assertRaises(
                    ValueError
                ):

                    parse_manual_endpoint(
                        "127.0.0.1",
                        port,
                    )


if __name__ == "__main__":

    unittest.main()
