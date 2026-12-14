
"""
LTM15 - VietType Race.

Network server configuration tests.
Author: Nguyen
"""

import io
import unittest

from contextlib import redirect_stderr

from common.constants import (
    DEFAULT_MAX_CLIENTS,
    DEFAULT_SERVER_HOST,
)

from server.config import (
    ServerConfig,
    parse_server_args,
)


class TestServerConfig(unittest.TestCase):

    def assert_invalid_args(self, args):

        with redirect_stderr(io.StringIO()):

            with self.assertRaises(SystemExit) as context:

                parse_server_args(args)

        self.assertEqual(
            context.exception.code,
            2,
        )

    # CFG01 - TCP-only compatibility

    def test_tcp_only_defaults(self):

        config = parse_server_args(
            ["--port", "19015"]
        )

        self.assertEqual(
            config.host,
            DEFAULT_SERVER_HOST,
        )

        self.assertEqual(config.port, 19015)

        self.assertEqual(
            config.max_clients,
            DEFAULT_MAX_CLIENTS,
        )

        self.assertIsNone(config.udp_port)

        self.assertFalse(config.discovery_enabled)

        self.assertEqual(
            config.server_name,
            "VietType Race",
        )

    # CFG02 - TCP and UDP configuration

    def test_tcp_udp_configuration(self):

        config = parse_server_args(
            [
                "--host", "127.0.0.1",
                "--port", "19015",
                "--udp-port", "18015",
                "--max-client", "20",
                "--server-name", "VietType Race LAN",
            ]
        )

        self.assertEqual(
            config.host,
            "127.0.0.1",
        )

        self.assertEqual(config.port, 19015)

        self.assertEqual(config.udp_port, 18015)

        self.assertEqual(config.max_clients, 20)

        self.assertEqual(
            config.server_name,
            "VietType Race LAN",
        )

        self.assertTrue(config.discovery_enabled)

    # CFG03 - Existing constructor compatibility

    def test_existing_constructor(self):

        config = ServerConfig(
            "127.0.0.1",
            19015,
            50,
        )

        self.assertFalse(config.discovery_enabled)

        self.assertIsNone(config.udp_port)

    # CFG04 - Same TCP and UDP port number

    def test_same_tcp_udp_port(self):

        config = parse_server_args(
            [
                "--port", "19015",
                "--udp-port", "19015",
            ]
        )

        self.assertEqual(
            config.port,
            config.udp_port,
        )

        self.assertTrue(config.discovery_enabled)

    # CFG05 - Invalid TCP port

    def test_invalid_tcp_port(self):

        for value in (
            "0",
            "-1",
            "65536",
            "abc",
        ):

            with self.subTest(value=value):

                self.assert_invalid_args(
                    ["--port", value]
                )

    # CFG06 - Invalid UDP port

    def test_invalid_udp_port(self):

        for value in (
            "0",
            "-1",
            "65536",
            "abc",
        ):

            with self.subTest(value=value):

                self.assert_invalid_args(
                    [
                        "--port", "19015",
                        "--udp-port", value,
                    ]
                )

    # CFG07 - Invalid server name

    def test_invalid_server_name(self):

        for name in (
            "",
            "   ",
            "x" * 101,
            "Invalid\nName",
        ):

            with self.subTest(name=name):

                self.assert_invalid_args(
                    [
                        "--port", "19015",
                        "--udp-port", "18015",
                        "--server-name", name,
                    ]
                )

    # CFG08 - Missing required TCP port

    def test_missing_tcp_port(self):

        self.assert_invalid_args(
            ["--udp-port", "18015"]
        )

    # CFG09 - Valid packet loss configuration

    def test_valid_loss(self):

        for value in (
            "0",
            "0.2",
            "0.5",
            "1",
        ):

            with self.subTest(value=value):

                config = parse_server_args(
                    [
                        "--port", "19015",
                        "--udp-port", "18015",
                        "--loss", value,
                    ]
                )

                self.assertEqual(
                    config.loss,
                    float(value),
                )

        config = parse_server_args(
            ["--port", "19015"]
        )

        self.assertEqual(config.loss, 0.0)

    # CFG10 - Invalid packet loss configuration

    def test_invalid_loss(self):

        for value in (
            "-0.1",
            "1.1",
            "abc",
            "nan",
            "inf",
        ):

            with self.subTest(value=value):

                self.assert_invalid_args(
                    [
                        "--port", "19015",
                        "--udp-port", "18015",
                        "--loss", value,
                    ]
                )

        # Positive loss requires UDP discovery.

        self.assert_invalid_args(
            [
                "--port", "19015",
                "--loss", "0.5",
            ]
        )

    # CFG11 - SQLite default vs Postgres and memory-only modes

    def test_persistence_mode_flags(self):
        diag_cfg = parse_server_args(["--port", "19015"])
        self.assertIsNone(diag_cfg.sqlite_path)
        self.assertFalse(diag_cfg.postgres_accounts)
        self.assertFalse(diag_cfg.sessions_enabled)

        default_cfg = parse_server_args(["--port", "19015", "--enable-guest"])
        self.assertEqual(default_cfg.sqlite_path, "data/db/viettype.db")
        self.assertFalse(default_cfg.postgres_accounts)
        self.assertTrue(default_cfg.sessions_enabled)

        sqlite_only = parse_server_args(["--port", "19015", "--sqlite-accounts"])
        self.assertEqual(sqlite_only.sqlite_path, "data/db/viettype.db")
        self.assertFalse(sqlite_only.enable_guest)
        self.assertTrue(sqlite_only.sessions_enabled)

        pg_cfg = parse_server_args(["--port", "19015", "--postgres-accounts"])
        self.assertTrue(pg_cfg.postgres_accounts)
        self.assertIsNone(pg_cfg.sqlite_path)

        mem_cfg = parse_server_args(["--port", "19015", "--enable-guest", "--no-db"])
        self.assertIsNone(mem_cfg.sqlite_path)
        self.assertTrue(mem_cfg.sessions_enabled)

        custom_sqlite = parse_server_args([
            "--port", "19015", "--enable-guest", "--sqlite-db", "tmp/custom.db",
        ])
        self.assertEqual(custom_sqlite.sqlite_path, "tmp/custom.db")

        self.assert_invalid_args(["--port", "19015", "--postgres-accounts", "--no-db"])
        self.assert_invalid_args(["--port", "19015", "--postgres-accounts", "--sqlite-accounts"])
        self.assert_invalid_args(["--port", "19015", "--sqlite-accounts", "--no-db"])


if __name__ == "__main__":

    unittest.main()
