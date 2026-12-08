"""Shared Unicode NFC normalization, word-aligned matching, and finish checks."""

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
import math
import re
import unicodedata

from common.constants import UNICODE_NORMALIZATION_FORM


_WORD_PATTERN = re.compile(r"\S+")
_MAX_DP_CELLS = 4096
_MIN_FINISH_LENGTH_RATIO = 0.7
_MAX_FINISH_EXTRA_FLOOR = 20


@dataclass(frozen=True, slots=True)
class _WordSpan:
    start: int
    end: int
    text: str


@dataclass(frozen=True, slots=True)
class TypingAlignmentResult:
    """Word-aligned typing evaluation shared across client live UI and server scoring."""

    statuses: tuple[str, ...]
    correct_chars: int
    typed_length: int
    target_length: int
    typed_words: int
    target_words: int
    min_length: int
    max_length: int
    can_finish: bool
    finish_issue: str | None
    normalized_typed: str


def normalize_nfc(text: str) -> str:
    """Normalize text to Unicode NFC without removing diacritics."""
    return unicodedata.normalize(UNICODE_NORMALIZATION_FORM, text)


def min_finish_length(total_chars: int) -> int:
    """Return minimum NFC length allowed before submission is considered too short."""
    if total_chars <= 0:
        return 0
    return max(1, math.ceil(total_chars * _MIN_FINISH_LENGTH_RATIO))


def max_finish_length(total_chars: int) -> int:
    """Return upper safe NFC length bound before rejecting as excessively long."""
    if total_chars <= 0:
        return 0
    return total_chars + max(_MAX_FINISH_EXTRA_FLOOR, total_chars // 2)


def _min_last_word_length(word_len: int) -> int:
    if word_len <= 1:
        return word_len
    return max(1, word_len - max(1, word_len // 4))


def _extract_word_spans(text: str) -> tuple[_WordSpan, ...]:
    return tuple(_WordSpan(m.start(), m.end(), m.group(0)) for m in _WORD_PATTERN.finditer(text))


def _align_large_word(target_word: str, typed_word: str, *, in_progress: bool) -> list[str]:
    m = len(target_word)
    n = len(typed_word)
    matcher = SequenceMatcher(None, target_word, typed_word, autojunk=False)
    statuses = ["pending" if in_progress else "wrong"] * m
    for tag, i1, i2, _j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for idx in range(i1, i2):
                statuses[idx] = "correct"
        elif tag == "replace":
            for idx in range(i1, i2):
                statuses[idx] = "wrong"
        elif tag == "delete":
            if not (in_progress and j2 == n and i2 == m):
                for idx in range(i1, i2):
                    statuses[idx] = "wrong"
    return statuses


def _align_word(target_word: str, typed_word: str, *, in_progress: bool) -> list[str]:
    """Align one typed token onto one target token with intra-word edit distance."""
    m = len(target_word)
    n = len(typed_word)
    if m == 0:
        return []
    if n == 0:
        return ["pending" if in_progress else "wrong"] * m

    prefix = 0
    limit = min(m, n)
    while prefix < limit and target_word[prefix] == typed_word[prefix]:
        prefix += 1

    statuses = ["correct"] * prefix
    t_rem = target_word[prefix:]
    p_rem = typed_word[prefix:]
    m_rem = len(t_rem)
    n_rem = len(p_rem)
    if m_rem == 0:
        return statuses
    if n_rem == 0:
        statuses.extend(["pending" if in_progress else "wrong"] * m_rem)
        return statuses

    if m_rem * n_rem > _MAX_DP_CELLS:
        statuses.extend(_align_large_word(t_rem, p_rem, in_progress=in_progress))
        return statuses

    # Action codes: 0=match, 1=substitute, 2=delete target char, 3=insert typed char.
    dp: list[list[tuple[int, int, int]]] = [
        [(0, 0, -1)] * (n_rem + 1) for _ in range(m_rem + 1)
    ]
    for j in range(1, n_rem + 1):
        dp[0][j] = (j, 0, 3)
    for i in range(1, m_rem + 1):
        dp[i][0] = (i, 0, 2)

    for i in range(1, m_rem + 1):
        t_ch = t_rem[i - 1]
        row = dp[i]
        prev_row = dp[i - 1]
        for j in range(1, n_rem + 1):
            diag = prev_row[j - 1]
            if t_ch == p_rem[j - 1]:
                best = (diag[0], diag[1] - 1, 0)
            else:
                best = (diag[0] + 1, diag[1], 1)
            up = prev_row[j]
            del_cand = (up[0] + 1, up[1], 2)
            if del_cand < best:
                best = del_cand
            left = row[j - 1]
            ins_cand = (left[0] + 1, left[1], 3)
            if ins_cand < best:
                best = ins_cand
            row[j] = best

    if in_progress:
        best_k = min(
            range(m_rem + 1),
            key=lambda k: (dp[k][n_rem][0], dp[k][n_rem][1], abs(k - n_rem), k),
        )
    else:
        best_k = m_rem

    rem_statuses = ["pending"] * m_rem
    i, j = best_k, n_rem
    while i > 0 or j > 0:
        action = dp[i][j][2]
        if action == 0:
            rem_statuses[i - 1] = "correct"
            i -= 1
            j -= 1
        elif action == 1:
            rem_statuses[i - 1] = "wrong"
            i -= 1
            j -= 1
        elif action == 2:
            rem_statuses[i - 1] = "wrong"
            i -= 1
        else:
            j -= 1

    statuses.extend(rem_statuses)
    return statuses


def _check_finish_state(
    *,
    target_len: int,
    typed_len: int,
    target_words: tuple[_WordSpan, ...],
    typed_words: tuple[_WordSpan, ...],
    statuses: Sequence[str],
    min_len: int,
    max_len: int,
) -> tuple[bool, str | None]:
    if target_len == 0 or typed_len == 0 or not typed_words:
        return False, "EMPTY"
    if typed_len > max_len:
        return False, "TOO_LONG"
    target_count = len(target_words)
    typed_count = len(typed_words)
    if typed_count < target_count:
        return False, "MISSING_WORDS"
    if typed_count > target_count:
        return False, "EXTRA_WORDS"
    if typed_len < min_len:
        return False, "TOO_SHORT"
    if target_count > 0:
        last_target = target_words[-1]
        last_typed = typed_words[-1]
        if len(last_typed.text) < _min_last_word_length(len(last_target.text)):
            return False, "INCOMPLETE_LAST_WORD"
        if statuses[last_target.end - 1] == "pending":
            return False, "INCOMPLETE_LAST_WORD"
    elif typed_len < target_len or statuses[-1] == "pending":
        return False, "INCOMPLETE_LAST_WORD"
    return True, None


def evaluate_typing_state(target: str, typed: str) -> TypingAlignmentResult:
    """Align typed NFC text to target by word boundaries with intra-word character diff."""
    target_nfc = normalize_nfc(target)
    typed_nfc = normalize_nfc(typed)
    target_len = len(target_nfc)
    typed_len = len(typed_nfc)
    min_len = min_finish_length(target_len)
    max_len = max_finish_length(target_len)

    if target_len == 0:
        return TypingAlignmentResult(
            statuses=(),
            correct_chars=0,
            typed_length=typed_len,
            target_length=0,
            typed_words=len(_extract_word_spans(typed_nfc)),
            target_words=0,
            min_length=0,
            max_length=0,
            can_finish=False,
            finish_issue="EMPTY",
            normalized_typed=typed_nfc,
        )

    target_words = _extract_word_spans(target_nfc)
    typed_words = _extract_word_spans(typed_nfc)
    target_count = len(target_words)
    typed_count = len(typed_words)
    has_trailing_ws = bool(typed_nfc) and typed_nfc[-1].isspace()

    statuses = ["pending"] * target_len

    if target_count == 0:
        statuses = _align_word(target_nfc, typed_nfc, in_progress=True)
    else:
        first_start = target_words[0].start
        if first_start > 0:
            lead_typed = typed_nfc[: typed_words[0].start] if typed_count > 0 else typed_nfc
            statuses[:first_start] = _align_word(
                target_nfc[:first_start], lead_typed, in_progress=(typed_count == 0),
            )

        for idx, t_word in enumerate(target_words):
            if idx < typed_count:
                word_in_progress = (idx == typed_count - 1) and (not has_trailing_ws)
                statuses[t_word.start : t_word.end] = _align_word(
                    t_word.text, typed_words[idx].text, in_progress=word_in_progress,
                )

            if idx + 1 < target_count:
                gap_start = t_word.end
                gap_end = target_words[idx + 1].start
                if idx + 1 < typed_count:
                    typed_gap = typed_nfc[typed_words[idx].end : typed_words[idx + 1].start]
                    statuses[gap_start:gap_end] = _align_word(
                        target_nfc[gap_start:gap_end], typed_gap, in_progress=False,
                    )
                elif idx == typed_count - 1 and has_trailing_ws:
                    typed_gap = typed_nfc[typed_words[idx].end :]
                    statuses[gap_start:gap_end] = _align_word(
                        target_nfc[gap_start:gap_end], typed_gap, in_progress=True,
                    )

        tail_start = target_words[-1].end
        if tail_start < target_len:
            if typed_count > target_count:
                typed_tail = typed_nfc[typed_words[target_count - 1].end : typed_words[target_count].start]
                statuses[tail_start:] = _align_word(
                    target_nfc[tail_start:], typed_tail, in_progress=False,
                )
            elif typed_count == target_count and has_trailing_ws:
                typed_tail = typed_nfc[typed_words[-1].end :]
                statuses[tail_start:] = _align_word(
                    target_nfc[tail_start:], typed_tail, in_progress=True,
                )

    correct_count = min(target_len, sum(1 for status in statuses if status == "correct"))
    can_finish, finish_issue = _check_finish_state(
        target_len=target_len,
        typed_len=typed_len,
        target_words=target_words,
        typed_words=typed_words,
        statuses=statuses,
        min_len=min_len,
        max_len=max_len,
    )
    return TypingAlignmentResult(
        statuses=tuple(statuses),
        correct_chars=correct_count,
        typed_length=typed_len,
        target_length=target_len,
        typed_words=typed_count,
        target_words=target_count,
        min_length=min_len,
        max_length=max_len,
        can_finish=can_finish,
        finish_issue=finish_issue,
        normalized_typed=typed_nfc,
    )


def count_correct_chars(target: str, typed: str) -> int:
    """Count word-aligned matching code points after NFC normalization."""
    return evaluate_typing_state(target, typed).correct_chars


def evaluate_characters(
    target: str, typed: str,
) -> tuple[tuple[str, ...], int, int, int]:
    """Return per-position status ('correct'/'wrong'/'pending') and NFC lengths."""
    state = evaluate_typing_state(target, typed)
    return state.statuses, state.correct_chars, state.typed_length, state.target_length
