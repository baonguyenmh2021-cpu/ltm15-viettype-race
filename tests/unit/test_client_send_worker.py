
"""
LTM15 - VietType Race.

Client send worker tests.
Author: Nguyen
"""

import socket
import unittest

from unittest.mock import Mock

from common.commands import ClientCommand

from common.constants import (
    MAX_TCP_FRAME_BYTES,
    PROTOCOL_VERSION,
)

from common.protocol import (
    encode_message,
)

from client.network.network_client import (
    NetworkClient,
)

from client.network.send_worker import (
    ClientSendWorker,
    SubmitResult,
)


# ==================================================
# 1. TEST HELPERS
# ==================================================

def hello_frame(request_id="r1"):

    return encode_message(
        ClientCommand.HELLO,
        {
            "req_id": request_id,
            "version": PROTOCOL_VERSION,
        },
    )


# ==================================================
# 2. QUEUE AND VALIDATION TESTS
# ==================================================

class TestClientSendWorker(unittest.TestCase):

    def setUp(self):

        self.client = Mock(
            spec=NetworkClient
        )

        self.client.is_connected = True
        self.client.is_closed = False

        def close_transport():

            self.client.is_connected = False
            self.client.is_closed = True

            return True

        self.client.close.side_effect = (
            close_transport
        )

        self.sock = Mock(
            spec=socket.socket
        )

        self.client.get_socket.return_value = (
            self.sock
        )

    def create_worker(
        self,
        capacity=3,
    ):

        worker = ClientSendWorker(
            self.client,
            queue_capacity=capacity,
        )

        def cleanup():

            worker.stop()

            if worker.ident is not None:

                worker.join(timeout=3)

                self.assertFalse(
                    worker.is_alive(),
                    "Send worker did not stop.",
                )

        self.addCleanup(cleanup)

        return worker

    # CSW01 - Invalid queue capacity

    def test_invalid_capacity(self):

        for capacity in (
            0,
            -1,
            True,
            1.5,
            "100",
        ):

            with self.subTest(
                capacity=capacity
            ):

                with self.assertRaises(ValueError):

                    ClientSendWorker(
                        self.client,
                        queue_capacity=capacity,
                    )

    # CSW02 - Invalid TCP frame

    def test_invalid_frame(self):

        worker = self.create_worker()

        frames = (
            b"",
            b"\n",
            b"HELLO",
            b"HELLO\nHELLO\n",
            b"HELLO\r\n",
            b"x" * (
                MAX_TCP_FRAME_BYTES + 1
            ) + b"\n",
            "HELLO\n",
            None,
        )

        for frame in frames:

            with self.subTest(frame=frame):

                with self.assertRaises(ValueError):

                    worker.submit(frame)

        self.assertEqual(
            worker.pending_count,
            0,
        )

    # CSW03 - Bounded queue and non-blocking submit

    def test_queue_capacity(self):

        worker = self.create_worker(
            capacity=2
        )

        self.assertEqual(
            worker.queue_capacity,
            2,
        )

        self.assertEqual(
            worker.submit(hello_frame("r1")),
            SubmitResult.ACCEPTED,
        )

        self.assertEqual(
            worker.submit(hello_frame("r2")),
            SubmitResult.ACCEPTED,
        )

        self.assertEqual(
            worker.submit(hello_frame("r3")),
            SubmitResult.FULL,
        )

        self.assertEqual(
            worker.pending_count,
            2,
        )

    # CSW04 - Stop before starting the thread

    def test_stop_before_start(self):

        worker = self.create_worker()

        worker.submit(
            hello_frame()
        )

        worker.stop()

        self.assertTrue(
            worker.is_stopping
        )

        self.assertTrue(
            self.client.is_closed
        )

        self.assertEqual(
            worker.pending_count,
            0,
        )

        self.assertEqual(
            worker.submit(hello_frame()),
            SubmitResult.CLOSED,
        )

        worker.start()
        worker.join(timeout=3)

        self.assertFalse(
            worker.is_alive()
        )

        self.sock.sendall.assert_not_called()

    # CSW05 - Closed transport

    def test_closed_transport(self):

        worker = self.create_worker()

        self.client.close()

        self.assertEqual(
            worker.submit(hello_frame()),
            SubmitResult.CLOSED,
        )

        with self.assertRaises(RuntimeError):

            ClientSendWorker(
                self.client
            )

    # CSW06 - Send timeout

    def test_send_timeout(self):

        worker = self.create_worker()

        error = socket.timeout(
            "Simulated send timeout"
        )

        self.sock.sendall.side_effect = error

        worker.submit(
            hello_frame("r1")
        )

        worker.submit(
            hello_frame("r2")
        )

        worker.start()
        worker.join(timeout=3)

        self.assertFalse(
            worker.is_alive()
        )

        self.assertIs(
            worker.failure,
            error,
        )

        self.assertTrue(
            self.client.is_closed
        )

        self.assertEqual(
            worker.pending_count,
            0,
        )

        self.sock.sendall.assert_called_once()

    # CSW07 - Socket write failure

    def test_socket_failure(self):

        worker = self.create_worker()

        error = BrokenPipeError(
            "Simulated broken pipe"
        )

        self.sock.sendall.side_effect = error

        worker.submit(
            hello_frame()
        )

        worker.start()
        worker.join(timeout=3)

        self.assertFalse(
            worker.is_alive()
        )

        self.assertIs(
            worker.failure,
            error,
        )

        self.assertTrue(
            self.client.is_closed
        )

        self.assertEqual(
            worker.submit(hello_frame()),
            SubmitResult.CLOSED,
        )

        self.assertEqual(
            worker.pending_count,
            0,
        )


# ==================================================
# 3. REAL TCP SOCKET TESTS
# ==================================================

class TestClientSendWorkerSocket(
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

        host, port = (
            listener.getsockname()
        )

        self.client = NetworkClient(
            host=host,
            port=port,
            connect_timeout=2.0,
            io_timeout=1.0,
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

        self.worker = ClientSendWorker(
            self.client,
            queue_capacity=10,
        )

        self.addCleanup(
            self.stop_worker
        )

    def stop_worker(self):

        self.worker.stop()

        if self.worker.ident is not None:

            self.worker.join(timeout=3)

            self.assertFalse(
                self.worker.is_alive(),
                "Send worker did not terminate.",
            )

    def read_exact(
        self,
        size,
    ):

        result = bytearray()

        while len(result) < size:

            chunk = self.peer.recv(
                size - len(result)
            )

            if not chunk:

                self.fail(
                    "TCP connection closed "
                    "before all bytes arrived."
                )

            result.extend(chunk)

        return bytes(result)

    # CSW08 - Real TCP FIFO transmission

    def test_fifo_transmission(self):

        frames = (
            hello_frame("r1"),
            hello_frame("r2"),
            hello_frame("r3"),
        )

        for frame in frames:

            self.assertEqual(
                self.worker.submit(frame),
                SubmitResult.ACCEPTED,
            )

        self.worker.start()

        expected = b"".join(frames)

        actual = self.read_exact(
            len(expected)
        )

        self.assertEqual(
            actual,
            expected,
        )

        self.assertIsNone(
            self.worker.failure
        )

    # CSW09 - Stop idle send worker

    def test_idle_shutdown(self):

        self.worker.start()

        self.stop_worker()

        self.assertTrue(
            self.worker.is_stopping
        )

        self.assertTrue(
            self.client.is_closed
        )

        self.assertIsNone(
            self.worker.failure
        )

        self.assertEqual(
            self.worker.pending_count,
            0,
        )

    # CSW10 - External transport shutdown

    def test_external_close(self):

        self.worker.start()

        self.client.close()

        self.worker.join(timeout=3)

        self.assertFalse(
            self.worker.is_alive()
        )

        self.assertTrue(
            self.worker.is_stopping
        )

        self.assertIsNone(
            self.worker.failure
        )

        self.assertEqual(
            self.worker.submit(hello_frame()),
            SubmitResult.CLOSED,
        )


if __name__ == "__main__":

    unittest.main()
