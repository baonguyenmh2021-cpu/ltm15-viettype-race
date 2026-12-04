
"""
LTM15 - VietType Race.

TCP process-level integration tests.
Author: Nguyen

These tests exercise the actual server entry point
in NETWORK_SMOKE_TEST mode.
"""

import socket
import subprocess
import sys
import tempfile
import time
import unittest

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


class TestConnectionIntegration(unittest.TestCase):

    # ==============================================
    # 1. SERVER SETUP
    # ==============================================

    def setUp(self):

        self.host = "127.0.0.1"
        self.port = self.find_available_port()

        self.temp_dir = tempfile.TemporaryDirectory()

        self.addCleanup(
            self.temp_dir.cleanup
        )

        self.log_path = (
            Path(self.temp_dir.name) / "server.log"
        )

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
            "-m",
            "server",
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--max-client",
            "3",
        ]

        with self.log_path.open("wb") as log_file:

            self.process = subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )

        self.addCleanup(self.stop_server)

        expected = (
            f"TCP server listening on "
            f"{self.host}:{self.port}"
        )

        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:

            if self.process.poll() is not None:

                self.fail(
                    "Server exited during startup:\n"
                    + self.read_server_log()
                )

            if expected in self.read_server_log():

                return

            time.sleep(0.05)

        self.fail(
            "Server startup timed out:\n"
            + self.read_server_log()
        )

    def read_server_log(self):

        return self.log_path.read_text(
            encoding="utf-8",
            errors="replace",
        )

    def stop_server(self):

        if self.process.poll() is not None:

            return

        self.process.terminate()

        try:

            self.process.wait(timeout=5)

        except subprocess.TimeoutExpired:

            self.process.kill()

            self.process.wait(timeout=5)

    # ==============================================
    # 2. CLIENT HELPERS
    # ==============================================

    def connect_client(self):

        client = socket.create_connection(
            (self.host, self.port),
            timeout=3,
        )

        client.settimeout(3)

        self.addCleanup(client.close)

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

            chunk = client.recv(1)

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

        self.assertIsNotNone(response)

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
        """
        Accept EOF or connection termination errors.

        Windows may report ConnectionAbortedError
        (WinError 10053) instead of ConnectionResetError.
        """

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
    # IT03 - COALESCED MESSAGES
    # ==============================================

    def test_multiple_messages(self):

        with self.connect_client() as client:

            frames = b"".join(
                self.hello_frame(request_id)
                for request_id in (
                    "r1",
                    "r2",
                    "r3",
                )
            )

            client.sendall(frames)

            for request_id in (
                "r1",
                "r2",
                "r3",
            ):

                response = self.read_response(
                    client
                )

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

            response = self.read_response(
                client
            )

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

        # Verify all admitted clients.

        for index, client in enumerate(clients):

            self.exchange_hello(
                client,
                f"active-{index}",
            )

        # The fourth client must be rejected.

        with self.connect_client() as rejected:

            self.assert_peer_closed(rejected)

        self.assert_server_alive()

        # Release one admitted connection.

        clients[0].shutdown(
            socket.SHUT_RDWR
        )

        clients[0].close()

        # Connection cleanup is asynchronous.
        # Retry until the server releases the slot.

        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:

            self.assert_server_alive()

            with self.connect_client() as replacement:

                try:

                    replacement.sendall(
                        self.hello_frame(
                            "replacement"
                        )
                    )

                    response = self.read_response(
                        replacement
                    )

                except (
                    ConnectionResetError,
                    ConnectionAbortedError,
                    BrokenPipeError,
                ):

                    # A connection may be rejected
                    # before the old slot is released.
                    #
                    # Windows can report WinError 10053.

                    response = None

                if response is not None:

                    self.assert_hello_response(
                        response,
                        "replacement",
                    )

                    break

            time.sleep(0.1)

        else:

            self.fail(
                "Connection slot was not released.\n"
                + self.read_server_log()
            )

        # Other clients must remain connected.

        self.exchange_hello(
            clients[1],
            "still-active-1",
        )

        self.exchange_hello(
            clients[2],
            "still-active-2",
        )

        self.assert_server_alive()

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
    # IT10 - BUSINESS SERVICES NOT AVAILABLE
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
