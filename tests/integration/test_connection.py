
"""
LTM15 - VietType Race.

TCP process-level integration tests.
Author: Nguyen

Windows-compatible process and log management.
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

from common.commands import ClientCommand, ServerMessage
from common.constants import (
    MAX_TCP_FRAME_BYTES,
    PROTOCOL_VERSION,
)
from common.protocol import (
    decode_message,
    encode_message,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

CONNECTION_ERRORS = (
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
)


class TestConnectionIntegration(unittest.TestCase):

    # ==============================================
    # 1. SERVER SETUP
    # ==============================================

    def setUp(self):
        self.host = "127.0.0.1"
        self.port = self.find_available_port()

        self.logs = deque(maxlen=500)
        self.log_lock = threading.Lock()
        self.ready = threading.Event()
        self.log_reader = None
        self.log_reader_error = None

        self.process = None

        self.start_server()

    def find_available_port(self):

        with socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        ) as sock:

            sock.bind(("127.0.0.1", 0))

            return sock.getsockname()[1]

    def start_server(self):

        command = [
            sys.executable,
            "-u",
            "-m",
            "server",
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--max-client",
            "3",
        ]

        environment = os.environ.copy()
        environment["PYTHONIOENCODING"] = "utf-8"

        self.process = subprocess.Popen(
            command,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=environment,
        )

        self.addCleanup(self.stop_server)

        self.log_reader = threading.Thread(
            target=self.collect_server_logs,
            name="integration-log-reader",
            daemon=True,
        )

        self.log_reader.start()

        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:

            if self.process.poll() is not None:

                self.fail(
                    "Server exited during startup:\n"
                    + self.read_server_log()
                )

            if self.ready.wait(timeout=0.05):

                self.assert_server_alive()
                return

        self.fail(
            "Server startup timed out:\n"
            + self.read_server_log()
        )

    # ==============================================
    # 2. IN-MEMORY LOG MANAGEMENT
    # ==============================================

    def collect_server_logs(self):
        """Read server output continuously into RAM."""

        expected = (
            f"TCP server listening on "
            f"{self.host}:{self.port}"
        )

        stream = self.process.stdout

        if stream is None:
            return

        try:

            for line in stream:

                with self.log_lock:
                    self.logs.append(line.rstrip())

                if expected in line:
                    self.ready.set()

        except Exception as error:
            self.log_reader_error = error

    def read_server_log(self):

        with self.log_lock:
            return "\n".join(self.logs)

    # ==============================================
    # 3. PROCESS CLEANUP
    # ==============================================

    def stop_server(self):
        """Stop only the subprocess created by this test."""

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

        # The child has stopped.
        # The log reader should now receive EOF.

        if (
            self.log_reader is not None
            and self.log_reader.ident is not None
        ):

            self.log_reader.join(timeout=3)

            self.assertFalse(
                self.log_reader.is_alive(),
                "Log reader did not terminate.",
            )

        # Close the pipe only after the reader exits.

        if process.stdout is not None:
            process.stdout.close()

        self.assertIsNone(
            self.log_reader_error,
            "Server log reader failed.",
        )

        self.assertIsNotNone(
            process.poll(),
            "Server process is still running.",
        )

    # ==============================================
    # 4. CLIENT HELPERS
    # ==============================================

    def connect_client(self, timeout=3):

        client = socket.create_connection(
            (self.host, self.port),
            timeout=timeout,
        )

        self.addCleanup(client.close)

        client.settimeout(timeout)

        return client

    def hello_frame(
        self,
        request_id="r1",
        version=PROTOCOL_VERSION,
    ):

        return encode_message(
            ClientCommand.HELLO,
            {
                "req_id": request_id,
                "version": version,
            },
        )

    def read_response(self, client):

        body = bytearray()

        while True:

            try:
                chunk = client.recv(1)

            except CONNECTION_ERRORS:

                if body:

                    self.fail(
                        "Connection lost during response."
                    )

                raise

            if not chunk:

                if body:

                    self.fail(
                        "Incomplete response at EOF."
                    )

                return None

            if chunk == b"\n":

                return decode_message(
                    bytes(body),
                    from_client=False,
                )

            body.extend(chunk)

            if len(body) > MAX_TCP_FRAME_BYTES:

                self.fail(
                    "Server response exceeds frame limit."
                )

    def assert_hello_response(
        self,
        response,
        request_id,
    ):

        self.assertIsNotNone(
            response,
            self.read_server_log(),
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

    def exchange_hello(
        self,
        client,
        request_id="r1",
    ):

        client.sendall(
            self.hello_frame(request_id)
        )

        response = self.read_response(client)

        self.assert_hello_response(
            response,
            request_id,
        )

    def assert_peer_closed(self, client):

        try:

            self.assertEqual(
                client.recv(1),
                b"",
            )

        except (
            ConnectionResetError,
            ConnectionAbortedError,
        ):

            pass

    def assert_server_alive(self):

        self.assertIsNone(
            self.process.poll(),
            self.read_server_log(),
        )

    def assert_healthy_connection(self):

        self.assert_server_alive()

        with self.connect_client() as client:

            self.exchange_hello(
                client,
                "health",
            )

    # ==============================================
    # IT01 - VALID HELLO
    # ==============================================

    def test_valid_hello(self):

        with self.connect_client() as client:

            self.exchange_hello(client)

        self.assert_server_alive()

    # ==============================================
    # IT02 - FRAGMENTED MESSAGE
    # ==============================================

    def test_fragmented_message(self):

        with self.connect_client() as client:

            frame = self.hello_frame("fragment")

            client.sendall(frame[:3])

            time.sleep(0.05)

            client.sendall(frame[3:-1])

            time.sleep(0.05)

            client.sendall(frame[-1:])

            response = self.read_response(client)

            self.assert_hello_response(
                response,
                "fragment",
            )

    # ==============================================
    # IT03 - MULTIPLE MESSAGES
    # ==============================================

    def test_multiple_messages(self):

        with self.connect_client() as client:

            request_ids = ("r1", "r2", "r3")

            frames = b"".join(
                self.hello_frame(request_id)
                for request_id in request_ids
            )

            client.sendall(frames)

            for request_id in request_ids:

                response = self.read_response(client)

                self.assert_hello_response(
                    response,
                    request_id,
                )

    # ==============================================
    # IT04 - MULTIPLE CLIENTS
    # ==============================================

    def test_multiple_clients(self):

        clients = [
            self.connect_client()
            for _ in range(3)
        ]

        for index, client in enumerate(clients):

            client.sendall(
                self.hello_frame(
                    f"client-{index}"
                )
            )

        for index, client in enumerate(clients):

            response = self.read_response(client)

            self.assert_hello_response(
                response,
                f"client-{index}",
            )

        self.assert_server_alive()

    # ==============================================
    # IT05 - CAPACITY AND SLOT REUSE
    # ==============================================

    def test_capacity_and_reuse(self):

        clients = [
            self.connect_client()
            for _ in range(3)
        ]

        # Verify three admitted clients.

        for index, client in enumerate(clients):

            self.exchange_hello(
                client,
                f"active-{index}",
            )

        # Reject the fourth client.

        with self.connect_client() as rejected:

            self.assert_peer_closed(rejected)

        self.assert_server_alive()

        # Release one connection slot.

        clients[0].shutdown(
            socket.SHUT_RDWR
        )

        clients[0].close()

        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:

            self.assert_server_alive()

            remaining = (
                deadline - time.monotonic()
            )

            if remaining <= 0:
                break

            with self.connect_client(
                timeout=min(3.0, remaining)
            ) as replacement:

                try:

                    replacement.sendall(
                        self.hello_frame("replacement")
                    )

                    response = self.read_response(
                        replacement
                    )

                except CONNECTION_ERRORS:

                    response = None

                if response is not None:

                    self.assert_hello_response(
                        response,
                        "replacement",
                    )

                    self.exchange_hello(
                        clients[1],
                        "still-active-1",
                    )

                    self.exchange_hello(
                        clients[2],
                        "still-active-2",
                    )

                    self.assert_server_alive()

                    return

            time.sleep(0.1)

        self.fail(
            "Connection slot was not released.\n"
            + self.read_server_log()
        )

    # ==============================================
    # IT06 - INVALID JSON
    # ==============================================

    def test_invalid_json(self):

        with self.connect_client() as client:

            client.sendall(
                b"HELLO|{broken}\n"
            )

            self.assert_peer_closed(client)

        self.assert_healthy_connection()

    # ==============================================
    # IT07 - INVALID PAYLOAD
    # ==============================================

    def test_invalid_payload(self):

        with self.connect_client() as client:

            client.sendall(
                b'HELLO|{"req_id":"bad"}\n'
            )

            self.assert_peer_closed(client)

        self.assert_healthy_connection()

    # ==============================================
    # IT08 - INVALID UTF-8
    # ==============================================

    def test_invalid_utf8(self):

        with self.connect_client() as client:

            client.sendall(
                b"HELLO|\xff\xfe\n"
            )

            self.assert_peer_closed(client)

        self.assert_healthy_connection()

    # ==============================================
    # IT09 - VERSION MISMATCH
    # ==============================================

    def test_version_mismatch(self):

        with self.connect_client() as client:

            client.sendall(
                self.hello_frame(
                    "wrong-version",
                    version="999.0",
                )
            )

            self.assert_peer_closed(client)

        self.assert_healthy_connection()

    # ==============================================
    # IT10 - BUSINESS COMMAND NOT AVAILABLE
    # ==============================================

    def test_business_command_not_available(self):

        with self.connect_client() as client:

            self.exchange_hello(client)

            frame = encode_message(
                ClientCommand.GUEST,
                {
                    "req_id": "guest",
                    "nickname": "Nguyen",
                },
            )

            client.sendall(frame)

            self.assert_peer_closed(client)

        self.assert_healthy_connection()


if __name__ == "__main__":

    unittest.main()
