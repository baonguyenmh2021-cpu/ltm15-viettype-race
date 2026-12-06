"""Unit tests for NFC text_utils, ScoringEngine, TypingEngine, ProgressService, and ProgressLimiter."""

import unicodedata
import unittest

from client.features.race.typing_engine import TypingEngine
from client.network.progress_limiter import ProgressLimiter
from common.enums import Difficulty, ParticipantState, RaceState
from common.error_codes import ErrorCode
from common.text_utils import count_correct_chars, evaluate_characters, normalize_nfc
from server.application.command_dispatcher import CommandRejected
from server.business.race.models import RaceParticipant, RaceSession, TextPassage
from server.business.race.progress_service import ProgressService
from server.business.race.scoring_engine import ScoringEngine


class TestScoringAndProgress(unittest.TestCase):
    def test_nfc_and_nfd_produce_identical_counts(self) -> None:
        target = "Tiếng Việt có dấu"
        typed_nfd = unicodedata.normalize("NFD", target)
        self.assertEqual(normalize_nfc(typed_nfd), target)
        self.assertEqual(count_correct_chars(target, typed_nfd), len(target))
        statuses, correct, typed_len, target_len = evaluate_characters(target, typed_nfd)
        self.assertEqual((correct, typed_len, target_len), (len(target), len(target), len(target)))
        self.assertTrue(all(s == "correct" for s in statuses))

    def test_scoring_engine_formula_and_validation(self) -> None:
        # C=50 chars, T=30s -> WPM = (50/5) / 0.5 = 20.0; Accuracy = 100.0
        target = "a" * 50
        res = ScoringEngine.calculate(target, target, 30_000_000_000)
        self.assertEqual((res.correct_chars, res.total_chars, res.duration_ms), (50, 50, 30_000))
        self.assertEqual((res.wpm, res.accuracy), (20.0, 100.0))

        # 80% accuracy boundary: 40 of 50 correct -> 80.0%
        partial = ("a" * 40) + ("b" * 10)
        res_partial = ScoringEngine.calculate(target, partial, 30_000_000_000)
        self.assertEqual((res_partial.correct_chars, res_partial.accuracy), (40, 80.0))

        with self.assertRaises(CommandRejected) as ctx_len:
            ScoringEngine.calculate(target, "a" * 49, 1_000_000_000)
        self.assertEqual(ctx_len.exception.code, ErrorCode.INVALID_FINISH_LENGTH)

        with self.assertRaises(CommandRejected) as ctx_dur:
            ScoringEngine.calculate(target, target, 0)
        self.assertEqual(ctx_dur.exception.code, ErrorCode.INVALID_DURATION)

    def test_typing_engine_marks_wrong_and_can_finish(self) -> None:
        engine = TypingEngine("Xin chào Việt Nam")
        snap1 = engine.evaluate("Xin xhào", elapsed_seconds=6.0)
        self.assertFalse(snap1.can_finish)
        self.assertEqual(snap1.statuses[4], "wrong")
        self.assertEqual(snap1.statuses[8], "pending")

        snap2 = engine.evaluate("Xin chào Việt Nam", elapsed_seconds=6.0)
        self.assertTrue(snap2.can_finish)
        self.assertEqual(snap2.correct_chars, engine.target_length)

    def test_progress_service_caps_at_five_per_second_and_builds_snapshot(self) -> None:
        text = TextPassage(
            text_version_id="v1",
            difficulty=Difficulty.EASY,
            content="a" * 60,
            char_count=60,
        )
        race = RaceSession(
            race_id="race1",
            room_id="room1",
            state=RaceState.RACING,
            generation=1,
            text=text,
            countdown_remaining=0,
            participants={"s1": RaceParticipant("s1", "An", state=ParticipantState.RACING)},
        )
        service = ProgressService(max_per_second=5)
        for i in range(1, 7):
            outcome = service.record_progress(race, "s1", i * 5, now_ns=1_000_000_000 + i * 10_000_000)
            if i <= 5:
                self.assertTrue(outcome.accepted)
            else:
                self.assertFalse(outcome.accepted)
                self.assertEqual(outcome.reason, "RATE_LIMITED")

        # Out-of-range dropped
        bad = service.record_progress(race, "s1", 61, now_ns=3_000_000_000)
        self.assertFalse(bad.accepted)
        self.assertEqual(bad.reason, "OUT_OF_RANGE")

        snap = service.build_snapshot(race)
        self.assertEqual(snap.players[0].correct_chars, 25)
        self.assertAlmostEqual(snap.players[0].progress, round(25 * 100.0 / 60, 2))

    def test_progress_limiter_coalesces_and_cancels_when_reverted(self) -> None:
        now = [10.0]
        limiter = ProgressLimiter(min_interval_seconds=0.2, clock=lambda: now[0])

        # First change sends immediately.
        self.assertEqual(limiter.update(5), 5)
        # No change -> None.
        self.assertIsNone(limiter.update(5))

        # Within 200ms -> buffered; later value replaces earlier.
        now[0] = 10.05
        self.assertIsNone(limiter.update(8))
        self.assertIsNone(limiter.update(12))
        self.assertTrue(limiter.has_pending)

        # Reverting back to 5 cancels pending update.
        self.assertIsNone(limiter.update(5))
        self.assertFalse(limiter.has_pending)

        # New value buffered, then flushed after 200ms.
        self.assertIsNone(limiter.update(15))
        now[0] = 10.25
        self.assertEqual(limiter.flush(), 15)


if __name__ == "__main__":
    unittest.main()
