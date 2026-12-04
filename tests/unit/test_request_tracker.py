
"""
LTM15 - VietType Race.

Client request tracker tests.
Author: Nguyen
"""

import unittest

from concurrent.futures import ThreadPoolExecutor

from common.commands import (
    ClientCommand,
    ServerMessage,
)

from common.protocol import DecodedMessage

from client.network.request_tracker import (
    RequestStatus,
    RequestTracker,
    RequestTrackerFullError,
    ResponseCorrelationError,
)


# ==================================================
# 1. TEST HELPERS
# ==================================================

class FakeClock:
    """Deterministic monotonic clock for tests."""

    def __init__(self):

        self.now = 100.0

    def __call__(self):

        return self.now

    def advance(self, seconds):

        self.now += seconds


def ok_message(request, **overrides):

    payload = {
        "req_id": request.request_id,
        "cmd": request.command.value,
        "data": {},
    }

    payload.update(overrides)

    return DecodedMessage(
        command=ServerMessage.OK,
        payload=payload,
    )


def error_message(
    request,
    code=3,
    **overrides,
):

    payload = {
        "req_id": request.request_id,
        "cmd": request.command.value,
        "message": "Request rejected",
    }

    payload.update(overrides)

    return DecodedMessage(
        command=ServerMessage.ERR,
        payload=payload,
        error_code=code,
    )


# ==================================================
# 2. REQUEST TRACKER TESTS
# ==================================================

class TestRequestTracker(unittest.TestCase):

    def setUp(self):

        self.clock = FakeClock()

        self.tracker = RequestTracker(
            capacity=3,
            clock=self.clock,
        )

    def register(
        self,
        command=ClientCommand.HELLO,
        timeout=5.0,
    ):

        return self.tracker.register(
            command,
            timeout=timeout,
        )

    # ==============================================
    # RT01 - Register unique request IDs
    # ==============================================

    def test_register_unique_requests(self):

        first = self.register()

        second = self.register(
            ClientCommand.GET_PROFILE
        )

        self.assertEqual(
            first.request_id,
            "q1",
        )

        self.assertEqual(
            second.request_id,
            "q2",
        )

        self.assertEqual(
            first.created_at,
            100.0,
        )

        self.assertEqual(
            first.deadline,
            105.0,
        )

        self.assertEqual(
            self.tracker.pending_count,
            2,
        )

        self.assertEqual(
            self.tracker.get(first.request_id),
            first,
        )

        self.assertEqual(
            self.tracker.snapshot(),
            (first, second),
        )

    # ==============================================
    # RT02 - Reject one-way and invalid commands
    # ==============================================

    def test_invalid_commands(self):

        commands = (
            ClientCommand.PROGRESS,
            ClientCommand.PONG,
            ServerMessage.PING,
            "HELLO",
            None,
        )

        for command in commands:

            with self.subTest(command=command):

                with self.assertRaises(ValueError):

                    self.tracker.register(
                        command,
                        timeout=5,
                    )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT03 - Invalid capacity and timeout
    # ==============================================

    def test_invalid_configuration(self):

        for capacity in (
            0,
            -1,
            True,
            1.5,
            "32",
        ):

            with self.subTest(capacity=capacity):

                with self.assertRaises(ValueError):

                    RequestTracker(
                        capacity=capacity
                    )

        for timeout in (
            0,
            -1,
            True,
            float("inf"),
            float("nan"),
            "5",
        ):

            with self.subTest(timeout=timeout):

                with self.assertRaises(ValueError):

                    self.register(
                        timeout=timeout
                    )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT04 - Pending capacity and slot reuse
    # ==============================================

    def test_capacity_and_reuse(self):

        first = self.register()
        self.register()
        self.register()

        self.assertEqual(
            self.tracker.pending_count,
            3,
        )

        with self.assertRaises(
            RequestTrackerFullError
        ):

            self.register()

        result = self.tracker.resolve(
            ok_message(first)
        )

        self.assertEqual(
            result.status,
            RequestStatus.OK,
        )

        replacement = self.register()

        self.assertEqual(
            replacement.request_id,
            "q4",
        )

        self.assertEqual(
            self.tracker.pending_count,
            3,
        )

    # ==============================================
    # RT05 - Resolve responses out of order
    # ==============================================

    def test_out_of_order_responses(self):

        first = self.register(
            ClientCommand.GET_PROFILE
        )

        second = self.register(
            ClientCommand.LIST_ROOMS
        )

        self.clock.advance(0.5)

        result = self.tracker.resolve(
            ok_message(second)
        )

        self.assertEqual(
            result.request,
            second,
        )

        self.assertEqual(
            result.status,
            RequestStatus.OK,
        )

        self.assertTrue(
            result.succeeded
        )

        self.assertEqual(
            result.elapsed_seconds,
            0.5,
        )

        self.assertEqual(
            self.tracker.pending_count,
            1,
        )

        self.assertEqual(
            self.tracker.get(first.request_id),
            first,
        )

        self.clock.advance(0.5)

        result = self.tracker.resolve(
            ok_message(first)
        )

        self.assertEqual(
            result.request,
            first,
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT06 - Preserve numeric server error
    # ==============================================

    def test_error_response(self):

        request = self.register(
            ClientCommand.FINISH
        )

        message = error_message(
            request,
            code=9999,
        )

        result = self.tracker.resolve(
            message
        )

        self.assertEqual(
            result.status,
            RequestStatus.ERR,
        )

        self.assertFalse(
            result.succeeded
        )

        self.assertEqual(
            result.response.error_code,
            9999,
        )

        self.assertIs(
            result.response,
            message,
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT07 - Events and nullable ERR correlation
    # ==============================================

    def test_events_and_uncorrelated_error(self):

        request = self.register()

        ping = DecodedMessage(
            command=ServerMessage.PING,
            payload={
                "ping_id": "ping-1",
            },
        )

        self.assertIsNone(
            self.tracker.resolve(ping)
        )

        uncorrelated = error_message(
            request,
            req_id=None,
            cmd=None,
        )

        self.assertIsNone(
            self.tracker.resolve(
                uncorrelated
            )
        )

        self.assertEqual(
            self.tracker.pending_count,
            1,
        )

        # ERR with a known request ID but null cmd
        # can still identify the pending request.

        result = self.tracker.resolve(
            error_message(
                request,
                cmd=None,
            )
        )

        self.assertEqual(
            result.status,
            RequestStatus.ERR,
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT08 - Unknown and duplicate response
    # ==============================================

    def test_unknown_and_duplicate_response(self):

        request = self.register()

        unknown = ok_message(
            request,
            req_id="unknown",
        )

        self.assertIsNone(
            self.tracker.resolve(unknown)
        )

        self.assertEqual(
            self.tracker.pending_count,
            1,
        )

        response = ok_message(
            request
        )

        self.assertIsNotNone(
            self.tracker.resolve(response)
        )

        self.assertIsNone(
            self.tracker.resolve(response)
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT09 - Response command mismatch
    # ==============================================

    def test_command_mismatch(self):

        request = self.register(
            ClientCommand.READY
        )

        wrong_response = ok_message(
            request,
            cmd="FINISH",
        )

        with self.assertRaises(
            ResponseCorrelationError
        ):

            self.tracker.resolve(
                wrong_response
            )

        # Invalid response must not consume
        # the original pending request.

        self.assertEqual(
            self.tracker.get(request.request_id),
            request,
        )

        result = self.tracker.resolve(
            ok_message(request)
        )

        self.assertEqual(
            result.status,
            RequestStatus.OK,
        )

    # ==============================================
    # RT10 - Malformed response envelopes
    # ==============================================

    def test_malformed_response(self):

        request = self.register()

        invalid_messages = (
            DecodedMessage(
                command=ServerMessage.OK,
                payload={},
            ),
            ok_message(
                request,
                req_id=None,
            ),
            ok_message(
                request,
                cmd=None,
            ),
            ok_message(
                request,
                data=[],
            ),
            error_message(
                request,
                code=0,
            ),
            error_message(
                request,
                message="",
            ),
            DecodedMessage(
                command=ClientCommand.HELLO,
                payload={},
            ),
        )

        for message in invalid_messages:

            with self.subTest(message=message):

                with self.assertRaises(
                    ResponseCorrelationError
                ):

                    self.tracker.resolve(
                        message
                    )

        self.assertEqual(
            self.tracker.pending_count,
            1,
        )

    # ==============================================
    # RT11 - Expire only overdue requests
    # ==============================================

    def test_expire_requests(self):

        first = self.register(
            timeout=2
        )

        second = self.register(
            timeout=5
        )

        self.clock.advance(2)

        expired = self.tracker.expire()

        self.assertEqual(
            len(expired),
            1,
        )

        self.assertEqual(
            expired[0].request,
            first,
        )

        self.assertEqual(
            expired[0].status,
            RequestStatus.TIMEOUT,
        )

        self.assertIsNone(
            expired[0].response
        )

        self.assertEqual(
            self.tracker.get(second.request_id),
            second,
        )

        # Late response cannot restore an expired
        # request or complete another request.

        self.assertIsNone(
            self.tracker.resolve(
                ok_message(first)
            )
        )

        self.assertEqual(
            self.tracker.expire(),
            (),
        )

        self.clock.advance(3)

        expired = self.tracker.expire()

        self.assertEqual(
            expired[0].request,
            second,
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

    # ==============================================
    # RT12 - Response at or after deadline
    # ==============================================

    def test_response_at_deadline(self):

        request = self.register(
            timeout=5
        )

        self.clock.advance(5)

        result = self.tracker.resolve(
            ok_message(request)
        )

        self.assertEqual(
            result.status,
            RequestStatus.TIMEOUT,
        )

        self.assertIsNone(
            result.response
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

        self.assertIsNone(
            self.tracker.resolve(
                ok_message(request)
            )
        )

    # ==============================================
    # RT13 - Cancel one or all requests
    # ==============================================

    def test_cancel_requests(self):

        first = self.register()
        second = self.register()
        third = self.register()

        result = self.tracker.cancel(
            first.request_id
        )

        self.assertEqual(
            result.status,
            RequestStatus.CANCELLED,
        )

        self.assertEqual(
            result.request,
            first,
        )

        self.assertIsNone(
            self.tracker.cancel(first.request_id)
        )

        results = self.tracker.cancel_all()

        self.assertEqual(
            tuple(
                result.request
                for result in results
            ),
            (second, third),
        )

        self.assertTrue(
            all(
                result.status
                is RequestStatus.CANCELLED
                for result in results
            )
        )

        self.assertEqual(
            self.tracker.pending_count,
            0,
        )

        self.assertEqual(
            self.tracker.cancel_all(),
            (),
        )

        replacement = self.register()

        self.assertEqual(
            replacement.request_id,
            "q4",
        )

    # ==============================================
    # RT14 - Concurrent registration
    # ==============================================

    def test_concurrent_registration(self):

        tracker = RequestTracker(
            capacity=16,
            clock=self.clock,
        )

        def submit_request(index):

            try:

                request = tracker.register(
                    ClientCommand.GET_PROFILE,
                    timeout=5,
                )

            except RequestTrackerFullError:

                return None

            return request.request_id

        with ThreadPoolExecutor(
            max_workers=8
        ) as executor:

            results = list(
                executor.map(
                    submit_request,
                    range(40),
                )
            )

        accepted = [
            request_id
            for request_id in results
            if request_id is not None
        ]

        self.assertEqual(
            len(accepted),
            16,
        )

        self.assertEqual(
            len(set(accepted)),
            16,
        )

        self.assertEqual(
            results.count(None),
            24,
        )

        self.assertEqual(
            tracker.pending_count,
            16,
        )

        self.assertEqual(
            len(tracker.cancel_all()),
            16,
        )

        self.assertEqual(
            tracker.pending_count,
            0,
        )


if __name__ == "__main__":

    unittest.main()
