"""Server-authoritative typing score calculator (WPM, Accuracy, duration)."""

from dataclasses import dataclass

from common.constants import CHARS_PER_WORD, SECONDS_PER_MINUTE
from common.error_codes import ErrorCode
from common.text_utils import count_correct_chars, normalize_nfc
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


class ScoringEngine:
    """Pure scoring logic shared across multiplayer races."""

    @staticmethod
    def calculate(target: str, typed: str, duration_ns: int) -> ScoreResult:
        target_nfc = normalize_nfc(target)
        typed_nfc = normalize_nfc(typed)
        total_chars = len(target_nfc)
        if len(typed_nfc) != total_chars:
            raise CommandRejected(ErrorCode.INVALID_FINISH_LENGTH)
        if type(duration_ns) is not int or duration_ns <= 0:
            raise CommandRejected(ErrorCode.INVALID_DURATION)

        correct_chars = count_correct_chars(target_nfc, typed_nfc)
        duration_ms = max(1, round(duration_ns / NANOSECONDS_PER_MILLISECOND))
        minutes = duration_ns / (NANOSECONDS_PER_SECOND * SECONDS_PER_MINUTE)
        wpm = round((correct_chars / CHARS_PER_WORD) / minutes, 2)
        accuracy = round((100.0 * correct_chars) / total_chars, 2)
        return ScoreResult(
            correct_chars=correct_chars,
            total_chars=total_chars,
            duration_ns=duration_ns,
            duration_ms=duration_ms,
            wpm=wpm,
            accuracy=accuracy,
        )
