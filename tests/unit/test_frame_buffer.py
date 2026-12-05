
"""
LTM15 - VietType Race.

Unit tests for TCP stream framing.
Reference: BTN7 split_lines() and VTRP Specification.
Author: Nguyen
"""

import unittest

from common.commands import ClientCommand
from common.constants import MAX_TCP_FRAME_BYTES
from common.error_codes import DraftErrorCode

from common.protocol import (
    FrameBuffer,
    LineTooLong,
    ProtocolError,
    encode_message,
    decode_message,
)


class TestFrameBuffer(unittest.TestCase):

    def setUp(self):
        self.buffer = FrameBuffer()

    # FB01 - Single complete frame

    def test_single_frame(self):
        frames = list(
            self.buffer.feed(b"LOGIN|{}\n")
        )

        self.assertEqual(frames, [b"LOGIN|{}"])
        self.assertEqual(self.buffer.pending_bytes, 0)

    # FB02 - Fragmented frame

    def test_fragmented_frame(self):
        self.assertEqual(
            list(self.buffer.feed(b"LOGIN|")),
            [],
        )

        self.assertEqual(self.buffer.pending_bytes, 6)

        self.assertEqual(
            list(self.buffer.feed(b"{}\n")),
            [b"LOGIN|{}"],
        )

        self.assertEqual(self.buffer.pending_bytes, 0)

    # FB03 - Multiple frames in one chunk

    def test_multiple_frames(self):
        frames = list(
            self.buffer.feed(
                b"LOGIN|{}\nREADY|{}\nQUIT|{}\n"
            )
        )

        self.assertEqual(
            frames,
            [
                b"LOGIN|{}",
                b"READY|{}",
                b"QUIT|{}",
            ],
        )

    # FB04 - Complete frame and incomplete tail

    def test_incomplete_tail(self):
        frames = list(
            self.buffer.feed(
                b"LOGIN|{}\nREADY|"
            )
        )

        self.assertEqual(frames, [b"LOGIN|{}"])
        self.assertEqual(self.buffer.pending_bytes, 6)

        self.assertEqual(
            list(self.buffer.feed(b"{}\n")),
            [b"READY|{}"],
        )

    # FB05 - UTF-8 fragmentation

    def test_utf8_fragmentation(self):
        payload = {
            "req_id": "q1",
            "room_id": "VN0001",
            "content": "Tiếng Việt",
        }

        raw = encode_message(
            ClientCommand.CHAT_ROOM,
            payload,
        )

        # Test every possible split position.
        for index in range(1, len(raw)):
            with self.subTest(index=index):
                buffer = FrameBuffer()

                first = list(
                    buffer.feed(raw[:index])
                )

                second = list(
                    buffer.feed(raw[index:])
                )

                frames = first + second

                self.assertEqual(len(frames), 1)

                decoded = decode_message(
                    frames[0],
                    from_client=True,
                )

                self.assertEqual(
                    decoded.payload,
                    payload,
                )

    # FB06 - Exact maximum frame size

    def test_exact_frame_limit(self):
        body = b"a" * MAX_TCP_FRAME_BYTES

        self.assertEqual(
            list(self.buffer.feed(body)),
            [],
        )

        self.assertEqual(
            self.buffer.pending_bytes,
            MAX_TCP_FRAME_BYTES,
        )

        frames = list(self.buffer.feed(b"\n"))

        self.assertEqual(frames, [body])
        self.assertFalse(self.buffer.closed)

    # FB07 - Oversized frame with LF

    def test_oversized_frame_with_lf(self):
        raw = (
            b"a" * (MAX_TCP_FRAME_BYTES + 1)
            + b"\n"
        )

        with self.assertRaises(LineTooLong) as ctx:
            list(self.buffer.feed(raw))

        self.assertEqual(
            ctx.exception.code,
            DraftErrorCode.MESSAGE_TOO_LARGE,
        )

        self.assertTrue(self.buffer.closed)
        self.assertEqual(self.buffer.pending_bytes, 0)

    # FB08 - Oversized frame without LF

    def test_oversized_frame_without_lf(self):
        raw = b"a" * (MAX_TCP_FRAME_BYTES + 1)

        with self.assertRaises(LineTooLong):
            list(self.buffer.feed(raw))

        self.assertTrue(self.buffer.closed)
        self.assertEqual(self.buffer.pending_bytes, 0)

    # FB09 - Oversized fragmented frame

    def test_oversized_fragmented_frame(self):
        list(
            self.buffer.feed(
                b"a" * MAX_TCP_FRAME_BYTES
            )
        )

        with self.assertRaises(LineTooLong):
            list(self.buffer.feed(b"b"))

        self.assertTrue(self.buffer.closed)

    # FB10 - Preserve valid frames before failure

    def test_valid_frame_before_oversized_frame(self):
        raw = (
            b"LOGIN|{}\n"
            + b"a" * (MAX_TCP_FRAME_BYTES + 1)
            + b"\n"
        )

        iterator = self.buffer.feed(raw)

        self.assertEqual(
            next(iterator),
            b"LOGIN|{}",
        )

        with self.assertRaises(LineTooLong):
            next(iterator)

        self.assertTrue(self.buffer.closed)

    # FB11 - EOF with incomplete data

    def test_finish_with_incomplete_data(self):
        list(self.buffer.feed(b"LOGIN|"))

        discarded = self.buffer.finish()

        self.assertEqual(discarded, 6)
        self.assertTrue(self.buffer.closed)
        self.assertEqual(self.buffer.pending_bytes, 0)

        # Repeated cleanup must be safe.
        self.assertEqual(self.buffer.finish(), 0)

        with self.assertRaises(RuntimeError):
            list(self.buffer.feed(b"{}\n"))

    # FB12 - Empty frame

    def test_empty_frame(self):
        frames = list(
            self.buffer.feed(b"\n")
        )

        self.assertEqual(frames, [b""])

        with self.assertRaises(ProtocolError) as ctx:
            decode_message(
                frames[0],
                from_client=True,
            )

        self.assertEqual(
            ctx.exception.code,
            DraftErrorCode.INVALID_MESSAGE,
        )

    # FB13 - Empty chunk

    def test_empty_chunk(self):
        list(self.buffer.feed(b"LOGIN|"))

        self.assertEqual(
            list(self.buffer.feed(b"")),
            [],
        )

        self.assertEqual(
            self.buffer.pending_bytes,
            6,
        )

        self.assertFalse(self.buffer.closed)

    # FB14 - Strict LF framing

    def test_crlf_is_not_silently_removed(self):
        frames = list(
            self.buffer.feed(b"LOGIN|{}\r\n")
        )

        self.assertEqual(
            frames,
            [b"LOGIN|{}\r"],
        )

        with self.assertRaises(ProtocolError):
            decode_message(
                frames[0],
                from_client=True,
            )

    # FB15 - Invalid input type

    def test_invalid_input_type(self):
        with self.assertRaises(TypeError):
            list(self.buffer.feed("LOGIN|{}\n"))


if __name__ == "__main__":
    unittest.main()
