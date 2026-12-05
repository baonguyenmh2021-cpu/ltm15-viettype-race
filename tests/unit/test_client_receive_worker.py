
"""
LTM15 - VietType Race.

Client receive worker tests.
Author: Nguyen
"""

import socket
import unittest

from unittest.mock import Mock

from common.commands import ServerMessage

from common.constants import (
    MAX_TCP_FRAME_BYTES,
    PROTOCOL_VERSION,
)

from common.protocol import (
    LineTooLong,
    ProtocolError,
    encode_message,
)

from client.network.network_client import (
    NetworkClient,
)

from client.network.receive_worker import (
    ClientReceiveWorker,
    IncomingQueueFullError,
)


# ==================================================
# 1. TEST MESSAGE HELPERS
# ==================================================

def ok_frame(request_id="r1"):

    return encode_message(
        ServerMessage.OK,
        {
            "req_id": request_id,
            "cmd": "HELLO",
            "data": {
                "version": PROTOCOL_VERSION,
                "mode": "NETWORK_SMOKE_TEST",
            },
        },
    )


def ping_frame():

    return encode_message(
        ServerMessage.PING,
        {
            "ping_id": "ping-1",
        },
    )


def chat_frame():

    return encode_message(
        ServerMessage.CHAT_MESSAGE,
        {
            "content": "Xin chào Việt Nam",
        },
    )


# ==================================================
# 2. MOCK SOCKET TESTS
# ==================================================

class TestClientReceiveWorker(
    unittest.TestCase
):

    def create_worker(
        self,
        capacity=10,
        *,
        on_ping=None,
    ):

        client = Mock(
            spec=NetworkClient
        )

        client.is_connected = True

        client.is_closed = False

        def close_transport():

            if client.is_closed:

                return False

            client.is_connected = False

            client.is_closed = True

            return True

        client.close.side_effect = (
            close_transport
        )

        sock = Mock(
            spec=socket.socket
        )

        client.get_socket.return_value = sock

        worker = ClientReceiveWorker(
            client,
            queue_capacity=capacity,
            on_ping=on_ping,
        )

        def cleanup():

            worker.stop()

            if worker.ident is not None:

                worker.join(timeout=3)

                self.assertFalse(
                    worker.is_alive(),
                    "Receive worker did not stop.",
                )

        self.addCleanup(cleanup)

        return worker, client, sock

    def test_invalid_ping_is_not_forwarded_to_the_heartbeat_handler(self):
        on_ping = Mock()
        worker, client, sock = self.create_worker(on_ping=on_ping)
        sock.recv.side_effect = [
            ping_frame() + encode_message(ServerMessage.PING, {"ping_id": "bad id"}),
            b"",
        ]
        self.run_worker(worker)
        on_ping.assert_called_once_with("ping-1")
        self.assertIsInstance(worker.failure, ProtocolError)
        self.assertIsNone(worker.read_nowait())
        self.assertTrue(client.is_closed)

    def run_worker(self, worker):

        worker.start()

        worker.join(timeout=3)

        self.assertFalse(
            worker.is_alive(),
            "Receive worker did not terminate.",
        )

    # ==============================================
    # CRW01 - Invalid configuration
    # ==============================================

    def test_invalid_configuration(self):

        client = Mock(
            spec=NetworkClient
        )

        client.is_connected = True

        for capacity in (
            0,
            -1,
            True,
            1.5,
            "256",
        ):

            with self.subTest(
                capacity=capacity
            ):

                with self.assertRaises(ValueError):

                    ClientReceiveWorker(
                        client,
                        queue_capacity=capacity,
                    )

        client.is_connected = False

        with self.assertRaises(RuntimeError):

            ClientReceiveWorker(client)

    # ==============================================
    # CRW02 - Multiple messages in one TCP chunk
    # ==============================================

    def test_coalesced_messages(self):

        worker, client, sock = (
            self.create_worker()
        )

        error_frame = (
            b'ERR|3|'
            b'{"req_id":"r2",'
            b'"cmd":"HELLO",'
            b'"message":"Invalid state"}\n'
        )

        sock.recv.side_effect = [
            ok_frame("r1")
            + error_frame
            + ping_frame(),
            b"",
        ]

        self.run_worker(worker)

        self.assertEqual(
            worker.pending_count,
            3,
        )

        first = worker.read_nowait()

        second = worker.read_nowait()

        third = worker.read_nowait()

        self.assertEqual(
            first.command,
            ServerMessage.OK,
        )

        self.assertEqual(
            first.payload["req_id"],
            "r1",
        )

        self.assertEqual(
            second.command,
            ServerMessage.ERR,
        )

        self.assertEqual(
            second.error_code,
            3,
        )

        self.assertEqual(
            third.command,
            ServerMessage.PING,
        )

        self.assertIsNone(
            worker.read_nowait()
        )

        self.assertIsNone(worker.failure)

        self.assertTrue(worker.peer_eof)

        self.assertTrue(client.is_closed)

    # ==============================================
    # CRW03 - Fragmented UTF-8 message
    # ==============================================

    def test_fragmented_unicode_message(self):

        worker, _, sock = (
            self.create_worker()
        )

        frame = chat_frame()

        # Simulate receiving one byte per recv.
        # This also splits multibyte UTF-8 characters.

        sock.recv.side_effect = (
            [bytes([value]) for value in frame]
            + [b""]
        )

        self.run_worker(worker)

        message = worker.read_nowait()

        self.assertIsNotNone(message)

        self.assertEqual(
            message.command,
            ServerMessage.CHAT_MESSAGE,
        )

        self.assertEqual(
            message.payload["content"],
            "Xin chào Việt Nam",
        )

        self.assertIsNone(
            worker.read_nowait()
        )

        self.assertIsNone(worker.failure)

    # ==============================================
    # CRW04 - Read timeout is not disconnection
    # ==============================================

    def test_timeout_then_valid_message(self):

        worker, _, sock = (
            self.create_worker()
        )

        sock.recv.side_effect = [
            socket.timeout(),
            socket.timeout(),
            ok_frame(),
            b"",
        ]

        self.run_worker(worker)

        message = worker.read_nowait()

        self.assertIsNotNone(message)

        self.assertEqual(
            message.command,
            ServerMessage.OK,
        )

        self.assertEqual(
            sock.recv.call_count,
            4,
        )

        self.assertIsNone(worker.failure)

    # ==============================================
    # CRW05 - Invalid server messages
    # ==============================================

    def test_invalid_messages(self):

        frames = (
            b"OK|{broken}\n",
            b"OK|\xff\xfe\n",
            b"UNKNOWN|{}\n",
            b'HELLO|{"version":"1.0"}\n',
            b"\n",
        )

        for frame in frames:

            with self.subTest(frame=frame):

                worker, client, sock = (
                    self.create_worker()
                )

                sock.recv.side_effect = [
                    frame,
                    ok_frame(),
                    b"",
                ]

                self.run_worker(worker)

                self.assertIsInstance(
                    worker.failure,
                    ProtocolError,
                )

                self.assertTrue(
                    client.is_closed
                )

                self.assertEqual(
                    worker.pending_count,
                    0,
                )

                sock.recv.assert_called_once()

    # ==============================================
    # CRW06 - Oversized frame after valid frame
    # ==============================================

    def test_oversized_frame(self):

        worker, client, sock = (
            self.create_worker()
        )

        oversized = b"x" * (
            MAX_TCP_FRAME_BYTES + 1
        )

        chunks = [
            oversized[index:index + 4096]
            for index in range(
                0,
                len(oversized),
                4096,
            )
        ]

        sock.recv.side_effect = (
            [ok_frame("valid")]
            + chunks
            + [b""]
        )

        self.run_worker(worker)

        self.assertIsInstance(
            worker.failure,
            LineTooLong,
        )

        self.assertTrue(
            client.is_closed
        )

        # The preceding valid message is retained.

        self.assertEqual(
            worker.pending_count,
            1,
        )

        message = worker.read_nowait()

        self.assertEqual(
            message.payload["req_id"],
            "valid",
        )

    # ==============================================
    # CRW07 - EOF during an incomplete frame
    # ==============================================

    def test_incomplete_frame_at_eof(self):

        worker, client, sock = (
            self.create_worker()
        )

        sock.recv.side_effect = [
            ok_frame()[:-1],
            b"",
        ]

        self.run_worker(worker)

        self.assertIsInstance(
            worker.failure,
            EOFError,
        )

        self.assertTrue(worker.peer_eof)

        self.assertTrue(client.is_closed)

        self.assertIsNone(
            worker.read_nowait()
        )

    # ==============================================
    # CRW08 - Incoming queue overflow
    # ==============================================

    def test_incoming_queue_full(self):

        worker, client, sock = (
            self.create_worker(capacity=2)
        )

        sock.recv.side_effect = [
            ok_frame("r1")
            + ok_frame("r2")
            + ok_frame("r3"),
            b"",
        ]

        self.run_worker(worker)

        self.assertEqual(
            worker.queue_capacity,
            2,
        )

        self.assertIsInstance(
            worker.failure,
            IncomingQueueFullError,
        )

        self.assertTrue(client.is_closed)

        self.assertEqual(
            worker.pending_count,
            2,
        )

        self.assertEqual(
            worker.read_nowait().payload["req_id"],
            "r1",
        )

        self.assertEqual(
            worker.read_nowait().payload["req_id"],
            "r2",
        )

        self.assertIsNone(
            worker.read_nowait()
        )

    # ==============================================
    # CRW09 - Socket receive failure
    # ==============================================

    def test_socket_failure(self):

        worker, client, sock = (
            self.create_worker()
        )

        error = ConnectionResetError(
            "Simulated receive failure"
        )

        sock.recv.side_effect = error

        self.run_worker(worker)

        self.assertIs(
            worker.failure,
            error,
        )

        self.assertTrue(client.is_closed)

        self.assertTrue(worker.is_stopping)

        self.assertFalse(worker.peer_eof)

    # ==============================================
    # CRW10 - Stop before starting worker
    # ==============================================

    def test_stop_before_start(self):

        worker, client, sock = (
            self.create_worker()
        )

        worker.stop()

        self.run_worker(worker)

        self.assertTrue(client.is_closed)

        self.assertTrue(worker.is_stopping)

        self.assertIsNone(worker.failure)

        self.assertIsNone(
            worker.read_nowait()
        )

        sock.recv.assert_not_called()


# ==================================================
# 3. REAL TCP SOCKET TESTS
# ==================================================

class TestClientReceiveWorkerSocket(
    unittest.TestCase
):

    def setUp(self):

        listener = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        self.addCleanup(listener.close)

        listener.bind(
            ("127.0.0.1", 0)
        )

        listener.listen()

        listener.settimeout(3)

        host, port = listener.getsockname()

        self.client = NetworkClient(
            host=host,
            port=port,
            connect_timeout=2.0,
            io_timeout=0.2,
        )

        self.addCleanup(
            self.client.close
        )

        self.client.connect()

        self.peer, _ = listener.accept()

        self.addCleanup(
            self.peer.close
        )

        self.peer.settimeout(3)

        self.worker = ClientReceiveWorker(
            self.client,
            queue_capacity=10,
        )

        self.addCleanup(
            self.stop_worker
        )

    def join_worker(self):

        self.worker.join(timeout=3)

        self.assertFalse(
            self.worker.is_alive(),
            "Receive worker did not terminate.",
        )

    def stop_worker(self):

        self.worker.stop()

        if self.worker.ident is not None:

            self.join_worker()

    # ==============================================
    # CRW11 - Real TCP receive and peer EOF
    # ==============================================

    def test_real_tcp_receive(self):

        self.worker.start()

        frames = (
            ok_frame("r1")
            + chat_frame()
            + ping_frame()
        )

        self.peer.sendall(
            frames[:5]
        )

        self.peer.sendall(
            frames[5:]
        )

        self.peer.shutdown(
            socket.SHUT_WR
        )

        self.join_worker()

        self.assertIsNone(
            self.worker.failure
        )

        self.assertTrue(
            self.worker.peer_eof
        )

        self.assertTrue(
            self.client.is_closed
        )

        messages = [
            self.worker.read_nowait()
            for _ in range(3)
        ]

        self.assertTrue(
            all(message is not None
                for message in messages)
        )

        self.assertEqual(
            [message.command
             for message in messages],
            [
                ServerMessage.OK,
                ServerMessage.CHAT_MESSAGE,
                ServerMessage.PING,
            ],
        )

        self.assertEqual(
            messages[1].payload["content"],
            "Xin chào Việt Nam",
        )

        self.assertIsNone(
            self.worker.read_nowait()
        )

    # ==============================================
    # CRW12 - External transport shutdown
    # ==============================================

    def test_external_close(self):

        self.worker.start()

        self.client.close()

        self.join_worker()

        self.assertTrue(
            self.client.is_closed
        )

        self.assertTrue(
            self.worker.is_stopping
        )

        self.assertIsNone(
            self.worker.failure
        )

        self.assertEqual(
            self.worker.pending_count,
            0,
        )


if __name__ == "__main__":

    unittest.main()
