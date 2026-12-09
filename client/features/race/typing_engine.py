"""Client-side NFC typing evaluation and temporary live metrics."""

from collections.abc import Sequence
from dataclasses import dataclass

from common.constants import CHARS_PER_WORD, SECONDS_PER_MINUTE
from common.text_utils import evaluate_typing_state, normalize_nfc


def format_initial_metrics(target_words: int, target_length: int) -> str:
    """Format zero-progress live metrics string for Race/Practice views."""
    return f"Tạm tính: 0.0 WPM · 100.0% · 0/{target_words} từ · 0/{target_length} đúng"


def format_typing_metrics(snap: "TypingSnapshot") -> str:
    """Format provisional WPM, accuracy, word count, and matched char progress."""
    return (
        f"Tạm tính: {snap.temp_wpm:.1f} WPM · {snap.temp_accuracy:.1f}%"
        f" · {snap.typed_words}/{snap.target_words} từ · {snap.correct_chars}/{snap.target_length} đúng"
    )


def parse_char_mistakes(raw: object) -> tuple[tuple[str, int], ...]:
    """Decode wire mistake records [{'char': str, 'count': int}, ...] safely."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        return ()
    parsed: list[tuple[str, int]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        char = item.get("char")
        count = item.get("count")
        if isinstance(char, str) and char and type(count) is int and count > 0:
            parsed.append((char, count))
    return tuple(sorted(parsed, key=lambda pair: (-pair[1], pair[0])))


def format_char_mistakes(mistakes: Sequence[tuple[str, int]], *, limit: int = 5) -> str:
    """Render top mistyped/missed characters concisely for Vietnamese UI labels."""
    if not mistakes:
        return "Không có ký tự sai"
    ordered = sorted(mistakes, key=lambda pair: (-pair[1], pair[0]))[:max(1, limit)]
    return ", ".join(f"'{char}' ({count})" for char, count in ordered)


def describe_typing_feedback(snap: "TypingSnapshot", *, ready_hint: str) -> tuple[str, bool, str]:
    """Return (hint_text, is_ready, warning_message) without nagging on extra intra-word chars."""
    if snap.finish_issue == "EXTRA_WORDS":
        extra_words = max(1, snap.typed_words - snap.target_words)
        return (
            "Đã mở khóa nhập liệu. Gõ tới từ cuối cùng và bấm Hoàn thành.",
            False,
            f"Đã nhập dư {extra_words} từ. Hãy xóa bớt từ thừa trước khi Hoàn thành.",
        )
    if snap.finish_issue == "TOO_LONG":
        return (
            "Đã mở khóa nhập liệu. Gõ tới từ cuối cùng và bấm Hoàn thành.",
            False,
            f"Nội dung đã vượt giới hạn độ dài an toàn ({snap.typed_length}/{snap.max_length} ký tự). Hãy rút gọn trước khi Hoàn thành.",
        )
    if snap.finish_issue == "TOO_SHORT":
        return (
            "Đã mở khóa nhập liệu. Hãy gõ đầy đủ nội dung các từ rồi bấm Hoàn thành.",
            False,
            "Nội dung đang thiếu quá nhiều ký tự so với đoạn văn gốc.",
        )
    if snap.can_finish:
        return ready_hint, True, ""
    return "Đã mở khóa nhập liệu. Gõ tới từ cuối cùng và bấm Hoàn thành.", False, ""


def group_status_runs(statuses: Sequence[str]) -> tuple[tuple[str, int, int], ...]:
    """Coalesce consecutive identical status labels into (status, start, end) spans."""
    if not statuses:
        return ()
    runs: list[tuple[str, int, int]] = []
    current = statuses[0]
    start = 0
    for idx in range(1, len(statuses)):
        if statuses[idx] != current:
            runs.append((current, start, idx))
            current = statuses[idx]
            start = idx
    runs.append((current, start, len(statuses)))
    return tuple(runs)


@dataclass(frozen=True, slots=True)
class TypingSnapshot:
    """Evaluated state of the current typing buffer against target NFC text."""

    statuses: tuple[str, ...]
    correct_chars: int
    typed_length: int
    target_length: int
    typed_words: int
    target_words: int
    max_length: int
    can_finish: bool
    finish_issue: str | None
    temp_wpm: float
    temp_accuracy: float
    normalized_typed: str


class TypingEngine:
    """Evaluate Vietnamese NFC typing progress without mutating the user's input."""

    def __init__(self, target_text: str) -> None:
        self._target = normalize_nfc(target_text)
        base = evaluate_typing_state(self._target, "")
        self._target_length = base.target_length
        self._target_words = base.target_words

    @property
    def target_length(self) -> int:
        return self._target_length

    @property
    def target_words(self) -> int:
        return self._target_words

    def evaluate(self, raw_typed: str, *, elapsed_seconds: float) -> TypingSnapshot:
        state = evaluate_typing_state(self._target, raw_typed)
        if elapsed_seconds > 0 and state.correct_chars > 0:
            minutes = elapsed_seconds / SECONDS_PER_MINUTE
            temp_wpm = round((state.correct_chars / CHARS_PER_WORD) / minutes, 1)
        else:
            temp_wpm = 0.0

        if state.can_finish:
            accuracy_denom = max(state.target_length, state.typed_length)
        else:
            attempted = sum(1 for status in state.statuses if status != "pending")
            accuracy_denom = max(attempted, state.typed_length)
        temp_accuracy = (
            round((100.0 * state.correct_chars) / accuracy_denom, 1)
            if accuracy_denom > 0 else 100.0
        )

        return TypingSnapshot(
            statuses=state.statuses,
            correct_chars=state.correct_chars,
            typed_length=state.typed_length,
            target_length=state.target_length,
            typed_words=state.typed_words,
            target_words=state.target_words,
            max_length=state.max_length,
            can_finish=state.can_finish,
            finish_issue=state.finish_issue,
            temp_wpm=temp_wpm,
            temp_accuracy=temp_accuracy,
            normalized_typed=state.normalized_typed,
        )
