"""Client-side NFC typing evaluation and temporary live metrics."""

from dataclasses import dataclass

from common.constants import CHARS_PER_WORD, SECONDS_PER_MINUTE
from common.text_utils import evaluate_characters, normalize_nfc


@dataclass(frozen=True, slots=True)
class TypingSnapshot:
    """Evaluated state of the current typing buffer against target NFC text."""

    statuses: tuple[str, ...]
    correct_chars: int
    typed_length: int
    target_length: int
    can_finish: bool
    temp_wpm: float
    temp_accuracy: float
    normalized_typed: str


class TypingEngine:
    """Evaluate Vietnamese NFC typing progress without mutating the user's input."""

    def __init__(self, target_text: str) -> None:
        self._target = normalize_nfc(target_text)
        self._target_length = len(self._target)

    @property
    def target_length(self) -> int:
        return self._target_length

    def evaluate(self, raw_typed: str, *, elapsed_seconds: float) -> TypingSnapshot:
        normalized = normalize_nfc(raw_typed)
        statuses, correct_chars, typed_length, target_length = evaluate_characters(
            self._target, normalized,
        )
        can_finish = typed_length == target_length and target_length > 0
        if elapsed_seconds > 0 and correct_chars > 0:
            minutes = elapsed_seconds / SECONDS_PER_MINUTE
            temp_wpm = round((correct_chars / CHARS_PER_WORD) / minutes, 1)
        else:
            temp_wpm = 0.0
        temp_accuracy = round((100.0 * correct_chars) / typed_length, 1) if typed_length > 0 else 100.0
        return TypingSnapshot(
            statuses=statuses,
            correct_chars=correct_chars,
            typed_length=typed_length,
            target_length=target_length,
            can_finish=can_finish,
            temp_wpm=temp_wpm,
            temp_accuracy=temp_accuracy,
            normalized_typed=normalized,
        )
