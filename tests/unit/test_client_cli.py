"""Unit tests for client CLI argument parsing, ConnectionView defaults, and headless selftest."""

import gc
import io
import socket
import threading
import tkinter as tk
import unittest
from contextlib import redirect_stderr, redirect_stdout
from queue import Queue

from client.__main__ import DEFAULT_TCP_PORT, DEFAULT_UDP_PORT, main, parse_client_args
from client.features.connection.controller import ConnectionController
from client.features.connection.view import ConnectionView
from client.network.udp_discovery import UDPDiscoveryClient
from common.constants import DEFAULT_CLIENT_HOST
from server.config import ServerConfig
from server.runtime import ServerRuntime


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class TestClientCli(unittest.TestCase):
    def test_parse_defaults_and_custom_flags(self) -> None:
        default_cfg = parse_client_args([])
        self.assertEqual(default_cfg.host, DEFAULT_CLIENT_HOST)
        self.assertEqual(default_cfg.port, DEFAULT_TCP_PORT)
        self.assertEqual(default_cfg.udp_port, DEFAULT_UDP_PORT)
        self.assertFalse(default_cfg.selftest)

        custom_cfg = parse_client_args(
            ["--host", "100.64.0.12", "--port", "9015", "--udp-port", "8015", "--selftest"]
        )
        self.assertEqual(custom_cfg.host, "100.64.0.12")
        self.assertEqual(custom_cfg.port, 9015)
        self.assertEqual(custom_cfg.udp_port, 8015)
        self.assertTrue(custom_cfg.selftest)

    def test_parse_rejects_invalid_host_or_port(self) -> None:
        for bad_args in (["--host", "not-an-ip"], ["--port", "70000"], ["--udp-port", "0"]):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    parse_client_args(bad_args)
            self.assertEqual(ctx.exception.code, 2)

    def test_selftest_succeeds_against_loopback_server_and_fails_when_closed(self) -> None:
        runtimes: Queue[ServerRuntime] = Queue(maxsize=1)

        def serve() -> None:
            runtime = ServerRuntime(ServerConfig("127.0.0.1", 0, 8, enable_guest=True))
            runtimes.put(runtime)
            runtime.run()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        runtime = runtimes.get(timeout=5)
        self.assertTrue(runtime.ready.wait(5))
        try:
            host, port = runtime.network.server.bound_address
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["--selftest", "--host", host, "--port", str(port)])
            self.assertEqual(code, 0)
            self.assertIn("Đạt:", out.getvalue())
        finally:
            runtime.request_shutdown()
            thread.join(timeout=10)

        closed_port = _unused_port()
        err_out = io.StringIO()
        with redirect_stdout(err_out):
            fail_code = main(["--selftest", "--host", "127.0.0.1", "--port", str(closed_port)])
        self.assertEqual(fail_code, 1)
        self.assertIn("SAI:", err_out.getvalue())

    def test_connection_view_uses_default_host_and_port(self) -> None:
        root = tk.Tk()
        root.withdraw()
        view = ConnectionView(
            root,
            ConnectionController(UDPDiscoveryClient(8015)),
            default_host="100.64.0.25",
            default_port=9015,
        )
        try:
            self.assertEqual(view.host.get(), "100.64.0.25")
            self.assertEqual(view.port.get(), "9015")
        finally:
            view._executor.shutdown(wait=False)
            root.destroy()
            del view, root
            gc.collect()


if __name__ == "__main__":
    unittest.main()
