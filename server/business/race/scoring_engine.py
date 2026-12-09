"""Server-authoritative typing score calculator (WPM, Accuracy, duration)."""

from dataclasses import dataclass

from common.constants import CHARS_PER_WORD, SECONDS_PER_MINUTE
from common.error_codes import ErrorCode
from common.text_utils import evaluate_typing_state, extract_char_mistakes
from server.application.command_dispatcher import CommandRejected


NANOSECONDS_PER_SECOND = 1_000_000_000
NANOSECONDS_PER_MILLISECOND = 1_000_000


@dataclass(frozen=True, slots=True)
class ScoreResult:
    """Computed race/practice scores derived from NFC content and server duration."""

    correct_chars: int
    total_chars: int
    duration_ns: int
    duration_ms: int
    wpm: float
    accuracy: float
    mistakes: tuple[tuple[str, int], ...] = ()


class ScoringEngine:
    """Pure scoring logic shared across multiplayer races and solo practice."""

    @staticmethod
    def calculate(target: str, typed: str, duration_ns: int) -> ScoreResult:
        state = evaluate_typing_state(target, typed)
        if not state.can_finish:
            raise CommandRejected(ErrorCode.INVALID_FINISH_LENGTH)
        if type(duration_ns) is not int or duration_ns <= 0:
            raise CommandRejected(ErrorCode.INVALID_DURATION)

        correct_chars = state.correct_chars
        total_chars = state.target_length
        duration_ms = max(1, round(duration_ns / NANOSECONDS_PER_MILLISECOND))
        minutes = duration_ns / (NANOSECONDS_PER_SECOND * SECONDS_PER_MINUTE)
        wpm = round((correct_chars / CHARS_PER_WORD) / minutes, 2)
        accuracy_denom = max(total_chars, state.typed_length)
        accuracy = round((100.0 * correct_chars) / accuracy_denom, 2)
        mistakes = extract_char_mistakes(target, typed)
        return ScoreResult(
            correct_chars=correct_chars,
            total_chars=total_chars,
            duration_ns=duration_ns,
            duration_ms=duration_ms,
            wpm=wpm,
            accuracy=accuracy,
            mistakes=mistakes,
        )
