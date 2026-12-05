
"""
LTM15 - VietType Race.

UDP and TCP integration tests.
Author: Nguyen

Coverage:
- UDP discovery followed by TCP HELLO.
- Recovery after simulated UDP packet loss.
- Manual connection after total UDP packet loss.
- TCP port conflict.
- UDP port conflict.
"""

import os
import socket
import subprocess
import sys
import threading
import time
import unittest

from collections import deque
from pathlib import Path
from unittest.mock import patch

from common.commands import (
    ClientCommand,
    ServerMessage,
)

from common.constants import (
    DISCOVERY_MAX_ATTEMPTS,
    MAX_TCP_FRAME_BYTES,
    PROTOCOL_VERSION,
)

from common.protocol import (
    decode_message,
    encode_message,
)

from client.network.udp_discovery import (
    UDPDiscoveryClient,
    parse_manual_endpoint,
)

from server.network.udp_discovery import (
    UDPDiscoveryServer,
)


PROJECT_ROOT = Path(
    __file__
).resolve().parents[2]

HOST = "127.0.0.1"

SERVER_NAME = "VietType Race Integration"


class TestUDPIntegration(unittest.TestCase):

    # ==============================================
    # 1. TEST SETUP
    # ==============================================

    def setUp(self):

        self.tcp_port = self.available_port(
            socket.SOCK_STREAM
        )

        self.udp_port = self.available_port(
            socket.SOCK_DGRAM
        )

        self.process = None
        self.reader = None
        self.reader_error = None

        self.logs = deque(maxlen=500)

        self.log_lock = threading.Lock()

        self.ready = threading.Event()

    def available_port(self, socket_type):

        with socket.socket(
            socket.AF_INET,
            socket_type,
        ) as sock:

            sock.bind((HOST, 0))

            return sock.getsockname()[1]

    def server_command(self, loss=0.0):

        return [
            sys.executable,
            "-u",
            "-m",
            "server",
            "--host",
            HOST,
            "--port",
            str(self.tcp_port),
            "--udp-port",
            str(self.udp_port),
            "--server-name",
            SERVER_NAME,
            "--max-client",
            "5",
            "--loss",
            str(loss),
        ]

    def environment(self):

        env = os.environ.copy()

        env["PYTHONIOENCODING"] = "utf-8"

        return env

    # ==============================================
    # 2. SERVER PROCESS MANAGEMENT
    # ==============================================

    def start_server(self, loss=0.0):

        self.process = subprocess.Popen(
            self.server_command(loss),
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            text=True,
            bufsize=1,
            env=self.environment(),
        )

        self.addCleanup(
            self.stop_server
        )

        self.reader = threading.Thread(
            target=self.collect_logs,
            name="udp-integration-log-reader",
            daemon=True,
        )

        self.reader.start()

        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:

            if self.process.poll() is not None:

                self.fail(
                    "Server exited during startup:\n"
                    + self.read_logs()
                )

            if self.ready.wait(timeout=0.05):

                self.assertIsNone(
                    self.process.poll(),
                    self.read_logs(),
                )

                return

        self.fail(
            "Network services did not start:\n"
            + self.read_logs()
        )

    # ==============================================
    # 3. IN-MEMORY LOG MANAGEMENT
    # ==============================================

    def collect_logs(self):

        try:

            for line in self.process.stdout:

                with self.log_lock:

                    self.logs.append(
                        line.rstrip()
                    )

                if "NETWORK SERVICES READY" in line:

                    self.ready.set()

        except Exception as error:

            self.reader_error = error

    def read_logs(self):

        with self.log_lock:

            return "\n".join(
                self.logs
            )

    # ==============================================
    # 4. PROCESS CLEANUP
    # ==============================================

    def stop_server(self):

        process = self.process

        if process is None:

            return

        if process.poll() is None:

            process.terminate()

            try:

                process.wait(timeout=5)

            except subprocess.TimeoutExpired:

                process.kill()

                process.wait(timeout=5)

        else:

            process.wait(timeout=5)

        if (
            self.reader is not None
            and self.reader.ident is not None
        ):

            self.reader.join(timeout=3)

            self.assertFalse(
                self.reader.is_alive(),
                "Log reader did not terminate.",
            )

        if process.stdout is not None:

            process.stdout.close()

        self.assertIsNone(
            self.reader_error,
            "Log reader failed.",
        )

        self.assertIsNotNone(
            process.poll(),
            "Server process did not terminate.",
        )

    # ==============================================
    # 5. NETWORK HELPERS
    # ==============================================

    def discovery_client(
        self,
        udp_port=None,
        timeout=0.5,
    ):

        if udp_port is None:

            udp_port = self.udp_port

        return UDPDiscoveryClient(
            udp_port=udp_port,
            broadcast_address=HOST,
            timeout=timeout,
        )

    def assert_hello(
        self,
        endpoint,
        request_id="integration",
    ):

        frame = encode_message(
            ClientCommand.HELLO,
            {
                "req_id": request_id,
                "version": PROTOCOL_VERSION,
            },
        )

        with socket.create_connection(
            endpoint,
            timeout=3,
        ) as client:

            client.settimeout(3)

            client.sendall(frame)

            with client.makefile("rb") as stream:

                raw = stream.readline(
                    MAX_TCP_FRAME_BYTES + 2
                )

        self.assertTrue(
            raw.endswith(b"\n"),
            self.read_logs(),
        )

        self.assertLessEqual(
            len(raw) - 1,
            MAX_TCP_FRAME_BYTES,
        )

        response = decode_message(
            raw[:-1],
            from_client=False,
        )

        self.assertEqual(
            response.command,
            ServerMessage.OK,
        )

        self.assertEqual(
            response.payload["req_id"],
            request_id,
        )

        self.assertEqual(
            response.payload["cmd"],
            "HELLO",
        )

        self.assertEqual(
            response.payload["data"]["version"],
            PROTOCOL_VERSION,
        )

        self.assertEqual(
            response.payload["data"]["mode"],
            "NETWORK_SMOKE_TEST",
        )

    def run_failed_server(self):

        return subprocess.run(
            self.server_command(),
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            text=True,
            timeout=20,
            env=self.environment(),
        )

    def reserve_socket(
        self,
        socket_type,
    ):

        sock = socket.socket(
            socket.AF_INET,
            socket_type,
        )

        self.addCleanup(sock.close)

        if hasattr(
            socket,
            "SO_EXCLUSIVEADDRUSE",
        ):

            sock.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_EXCLUSIVEADDRUSE,
                1,
            )

        sock.bind((HOST, 0))

        if socket_type == socket.SOCK_STREAM:

            sock.listen()

        return sock

    # ==============================================
    # UDI01 - DISCOVERY TO TCP
    # ==============================================

    def test_discovery_to_tcp(self):

        self.start_server(loss=0.0)

        client = self.discovery_client()

        servers = client.discover()

        self.assertEqual(
            len(servers),
            1,
            self.read_logs(),
        )

        server = servers[0]

        self.assertEqual(
            server.endpoint,
            (HOST, self.tcp_port),
        )

        self.assertEqual(
            server.server_name,
            SERVER_NAME,
        )

        self.assert_hello(
            server.endpoint
        )

        self.assertIsNone(
            self.process.poll()
        )

    # ==============================================
    # UDI02 - RECOVERY AFTER PACKET LOSS
    # ==============================================

    def test_retry_recovers_after_loss(self):

        server = UDPDiscoveryServer(
            host=HOST,
            udp_port=0,
            tcp_port=self.tcp_port,
            server_name=SERVER_NAME,
            loss=0.5,
        )

        thread_errors = []

        def run_server():

            try:

                server.serve_forever()

            except Exception as error:

                thread_errors.append(error)

        thread = threading.Thread(
            target=run_server,
            name="udp-loss-test",
            daemon=False,
        )

        def cleanup():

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

        self.addCleanup(cleanup)

        thread.start()

        self.assertTrue(
            server.ready.wait(timeout=5),
            "UDP server did not start.",
        )

        self.assertIsNotNone(
            server.bound_address
        )

        client = self.discovery_client(
            udp_port=server.bound_address[1],
            timeout=0.5,
        )

        # First two HERE responses are dropped.
        # The third HERE response is sent.

        with patch(
            "server.network.udp_discovery."
            "random.random",
            side_effect=[0.0, 0.0, 0.9],
        ) as random_value:

            servers = client.discover()

            self.assertEqual(
                random_value.call_count,
                3,
            )

        self.assertEqual(
            len(servers),
            1,
        )

        self.assertEqual(
            servers[0].endpoint,
            (HOST, self.tcp_port),
        )

    # ==============================================
    # UDI03 - TOTAL LOSS AND MANUAL FALLBACK
    # ==============================================

    def test_total_loss_manual_fallback(self):

        self.start_server(loss=1.0)

        client = self.discovery_client(
            timeout=0.25
        )

        with patch.object(
            client,
            "discover_once",
            wraps=client.discover_once,
        ) as attempt:

            servers = client.discover()

        self.assertEqual(
            servers,
            (),
        )

        self.assertEqual(
            attempt.call_count,
            DISCOVERY_MAX_ATTEMPTS,
        )

        endpoint = parse_manual_endpoint(
            HOST,
            str(self.tcp_port),
        )

        self.assert_hello(
            endpoint,
            request_id="manual-fallback",
        )

        self.assertIsNone(
            self.process.poll()
        )

    # ==============================================
    # UDI04 - TCP PORT CONFLICT
    # ==============================================

    def test_tcp_bind_failure(self):

        occupied = self.reserve_socket(
            socket.SOCK_STREAM
        )

        self.tcp_port = (
            occupied.getsockname()[1]
        )

        result = self.run_failed_server()

        self.assertEqual(
            result.returncode,
            1,
            result.stdout,
        )

        self.assertIn(
            "TCP service failed",
            result.stdout,
        )

        self.assertNotIn(
            "UDP discovery listening",
            result.stdout,
        )

        self.assertNotIn(
            "NETWORK SERVICES READY",
            result.stdout,
        )

    # ==============================================
    # UDI05 - UDP PORT CONFLICT
    # ==============================================

    def test_udp_bind_failure(self):

        occupied = self.reserve_socket(
            socket.SOCK_DGRAM
        )

        self.udp_port = (
            occupied.getsockname()[1]
        )

        result = self.run_failed_server()

        self.assertEqual(
            result.returncode,
            1,
            result.stdout,
        )

        self.assertIn(
            "TCP server listening",
            result.stdout,
        )

        self.assertIn(
            "UDP service failed",
            result.stdout,
        )

        self.assertIn(
            "TCP server stopped",
            result.stdout,
        )

        self.assertNotIn(
            "NETWORK SERVICES READY",
            result.stdout,
        )


if __name__ == "__main__":

    unittest.main()
