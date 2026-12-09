"""Unit tests for NFC text_utils, ScoringEngine, TypingEngine, ProgressService, and ProgressLimiter."""

import unicodedata
import unittest

from client.features.race.typing_engine import TypingEngine, describe_typing_feedback
from client.network.progress_limiter import ProgressLimiter
from common.enums import Difficulty, ParticipantState, RaceState
from common.error_codes import ErrorCode
from common.text_utils import (
    count_correct_chars, evaluate_characters, evaluate_typing_state, extract_char_mistakes,
    normalize_nfc,
)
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

    def test_word_aligned_missing_extra_chars_and_spaces_preserve_later_words(self) -> None:
        target = "Tiếng Việt có dấu"
        # Missing char + double space + extra char inside words, mixed in NFD form.
        typed_nfd = unicodedata.normalize("NFD", "Tieng  Viêệt có dâu")
        statuses, correct, typed_len, target_len = evaluate_characters(target, typed_nfd)
        self.assertEqual(count_correct_chars(target, typed_nfd), correct)
        self.assertEqual((correct, typed_len, target_len), (15, 19, 17))
        self.assertGreaterEqual(correct, 0)
        self.assertLessEqual(correct, target_len)
        self.assertEqual(statuses[2], "wrong")
        self.assertEqual(statuses[15], "wrong")
        self.assertTrue(all(statuses[i] == "correct" for i in (0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 16)))

        # Consecutive spaces only: 0 cascading errors, exact chars matched, accuracy penalized by max length.
        spaced_typed = "Tiếng   Việt    có dấu"
        state = evaluate_typing_state(target, spaced_typed)
        self.assertTrue(state.can_finish)
        self.assertIsNone(state.finish_issue)
        self.assertEqual(state.correct_chars, 17)
        res_spaced = ScoringEngine.calculate(target, spaced_typed, 30_000_000_000)
        self.assertEqual(res_spaced.correct_chars, 17)
        self.assertEqual(res_spaced.accuracy, round((100.0 * 17) / len(spaced_typed), 2))

        # Extra char in an earlier word allows finish and lowers provisional & final accuracy fairly.
        engine = TypingEngine(target)
        snap_extra = engine.evaluate("Tiếngg Việt có dấu", elapsed_seconds=6.0)
        self.assertTrue(snap_extra.can_finish)
        self.assertIsNone(snap_extra.finish_issue)
        self.assertEqual(snap_extra.correct_chars, 17)
        self.assertEqual(snap_extra.temp_accuracy, round((100.0 * 17) / 18, 1))
        res_extra = ScoringEngine.calculate(target, "Tiếngg Việt có dấu", 30_000_000_000)
        self.assertEqual(res_extra.accuracy, round((100.0 * 17) / 18, 2))

        # Missing char in an earlier word also submits cleanly.
        res_missing = ScoringEngine.calculate("Buổi sáng trên phố", "Bui sáng trên phố", 30_000_000_000)
        self.assertEqual(res_missing.correct_chars, 17)
        self.assertEqual(res_missing.accuracy, round((100.0 * 17) / 18, 2))

    def test_missing_or_extra_intra_word_space_preserves_subsequent_words(self) -> None:
        target = "Gõ phím tiếng Việt có dấu"

        # Missing 1 space between two adjacent words ("phímtiếng"): later words stay 'correct'.
        merged_typed = "Gõ phímtiếng Việt có dấu"
        statuses, correct, typed_len, target_len = evaluate_characters(target, merged_typed)
        self.assertEqual(count_correct_chars(target, merged_typed), correct)
        self.assertGreaterEqual(correct, 0)
        self.assertLessEqual(correct, target_len)
        self.assertEqual(correct, target_len - 1)  # only the missing space position is wrong
        self.assertEqual(statuses[7], "wrong")
        for idx, ch in enumerate(target):
            if idx != 7:
                self.assertEqual(statuses[idx], "correct", f"idx={idx} char={ch!r}")
        score_merged = ScoringEngine.calculate(target, merged_typed, 15_000_000_000)
        self.assertEqual(score_merged.correct_chars, target_len - 1)
        self.assertEqual(score_merged.accuracy, round((100.0 * (target_len - 1)) / target_len, 2))

        # Extra space inside a word ("ph ím"): later words & even split chars stay aligned/correct.
        split_typed = unicodedata.normalize("NFD", "Gõ ph ím tiếng Việt có dấu")
        split_statuses, split_correct, split_len, _ = evaluate_characters(target, split_typed)
        self.assertEqual(count_correct_chars(target, split_typed), split_correct)
        self.assertEqual(split_correct, target_len)
        self.assertTrue(all(s == "correct" for s in split_statuses))
        score_split = ScoringEngine.calculate(target, split_typed, 15_000_000_000)
        self.assertEqual(score_split.correct_chars, target_len)
        self.assertEqual(score_split.accuracy, round((100.0 * target_len) / len(target + " "), 2))

        # In-progress typing after forgetting a space keeps following typed prefix correct and tail pending.
        engine = TypingEngine(target)
        snap_mid = engine.evaluate("Gõ phímtiếng Vi", elapsed_seconds=4.0)
        self.assertFalse(snap_mid.can_finish)
        self.assertEqual(snap_mid.statuses[14:16], ("correct", "correct"))
        self.assertTrue(all(s == "pending" for s in snap_mid.statuses[16:]))

        # Genuine extra trailing word is still rejected even alongside a missing space.
        bad_extra = "Gõ phímtiếng Việt có dấu dư"
        bad_snap = engine.evaluate(bad_extra, elapsed_seconds=6.0)
        self.assertFalse(bad_snap.can_finish)
        self.assertEqual(bad_snap.finish_issue, "EXTRA_WORDS")
        _, _, warning = describe_typing_feedback(bad_snap, ready_hint="OK")
        self.assertIn("dư 1 từ", warning)
        with self.assertRaises(CommandRejected) as ctx:
            ScoringEngine.calculate(target, bad_extra, 10_000_000_000)
        self.assertEqual(ctx.exception.code, ErrorCode.INVALID_FINISH_LENGTH)

    def test_typing_in_progress_marks_untyped_tail_pending(self) -> None:
        engine = TypingEngine("Xin chào Việt Nam")
        snap_mid = engine.evaluate("Xin ch", elapsed_seconds=3.0)
        self.assertFalse(snap_mid.can_finish)
        self.assertEqual(snap_mid.finish_issue, "MISSING_WORDS")
        self.assertEqual(snap_mid.statuses[:6], ("correct",) * 6)
        self.assertEqual(snap_mid.statuses[6:], ("pending",) * 11)

        snap_last = engine.evaluate("Xin chà Việt Na", elapsed_seconds=5.0)
        self.assertFalse(snap_last.can_finish)
        self.assertEqual(snap_last.finish_issue, "INCOMPLETE_LAST_WORD")
        self.assertEqual(snap_last.statuses[7], "wrong")
        self.assertEqual(snap_last.statuses[9:13], ("correct",) * 4)
        self.assertEqual(snap_last.statuses[14:16], ("correct", "correct"))
        self.assertEqual(snap_last.statuses[16], "pending")

    def test_finish_rejects_empty_missing_extra_words_too_short_and_too_long(self) -> None:
        target = "Tiếng Việt có dấu đẹp lắm mỗi ngày"
        invalid_inputs = [
            "",
            "Tiếng Việt có",
            f"{target} thêm",
            "Tiếng Việt có dấu đẹp lắm mỗi ngà",
            "Tiếng Việt có dấu đẹp lắm mỗi n ",
            "a a a a a a a ngày",
            f"{target}{'x' * 100}",
        ]
        for bad in invalid_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(CommandRejected) as ctx:
                    ScoringEngine.calculate(target, bad, 10_000_000_000)
                self.assertEqual(ctx.exception.code, ErrorCode.INVALID_FINISH_LENGTH)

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

    def test_extract_char_mistakes_and_score_result_with_vietnamese_diacritics(self) -> None:
        target = "đẹp đều đặn lắm"
        typed_nfd = unicodedata.normalize("NFD", "dep  deuu dan lắm")
        mistakes = extract_char_mistakes(target, typed_nfd)
        mistake_dict = dict(mistakes)
        self.assertEqual(mistake_dict["đ"], 3)
        self.assertGreaterEqual(mistake_dict["ệ" if "ệ" in mistake_dict else "ề"], 1)
        self.assertNotIn(" ", mistake_dict)
        self.assertEqual(mistakes[0][0], "đ")

        score = ScoringEngine.calculate("Tiếng Việt đẹp lắm", "Tieng  Viêệt đẹp lắm", 10_000_000_000)
        self.assertEqual(score.mistakes, (("ế", 1),))
        clean_score = ScoringEngine.calculate("Tiếng Việt đẹp lắm", "Tiếng Việt đẹp lắm", 10_000_000_000)
        self.assertEqual(clean_score.mistakes, ())


if __name__ == "__main__":
    unittest.main()
