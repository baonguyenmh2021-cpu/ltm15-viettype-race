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
_WORD_ALIGN_BAND = 12
_WORD_SPLIT_MERGE_PENALTY = 5
_WORD_SKIP_PENALTY = 12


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
    missing_target_words: int = 0,
    extra_typed_words: int = 0,
    last_target_typed_len: int = 0,
) -> tuple[bool, str | None]:
    if target_len == 0 or typed_len == 0 or not typed_words:
        return False, "EMPTY"
    if typed_len > max_len:
        return False, "TOO_LONG"
    target_count = len(target_words)
    if missing_target_words > 0:
        return False, "MISSING_WORDS"
    if extra_typed_words > 0:
        return False, "EXTRA_WORDS"
    if typed_len < min_len:
        return False, "TOO_SHORT"
    if target_count > 0:
        last_target = target_words[-1]
        if last_target_typed_len < _min_last_word_length(len(last_target.text)):
            return False, "INCOMPLETE_LAST_WORD"
        if statuses[last_target.end - 1] == "pending":
            return False, "INCOMPLETE_LAST_WORD"
    elif typed_len < target_len or statuses[-1] == "pending":
        return False, "INCOMPLETE_LAST_WORD"
    return True, None


def _word_edit_distance(target_w: str, typed_w: str, *, in_progress: bool) -> int:
    """Compute token character edit distance (prefix-aware when typing in progress)."""
    if target_w == typed_w:
        return 0
    m, n = len(target_w), len(typed_w)
    if n == 0:
        return 0 if in_progress else m
    if in_progress and target_w.startswith(typed_w):
        return 0
    prev = list(range(n + 1))
    best_prefix = prev[n]
    for i, t_ch in enumerate(target_w, 1):
        curr = [i]
        for j, p_ch in enumerate(typed_w, 1):
            cost = 0 if t_ch == p_ch else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
        if curr[n] < best_prefix:
            best_prefix = curr[n]
    return best_prefix if in_progress else prev[n]


@dataclass(frozen=True, slots=True)
class _WordAlignOp:
    """One word-level alignment step covering target[t_start:t_end] with typed[p_start:p_end]."""

    kind: str  # 'match', 'split_typed', 'merge_target', 'skip_target', 'skip_typed'
    t_start: int
    t_end: int
    p_start: int
    p_end: int


def _align_word_sequences(
    target_words: tuple[_WordSpan, ...],
    typed_words: tuple[_WordSpan, ...],
    *,
    has_trailing_ws: bool,
    final: bool,
) -> tuple[_WordAlignOp, ...]:
    """Align target and typed word spans, recovering 1-word splits and 2-word merges."""
    m = len(target_words)
    n = len(typed_words)
    if n == 0:
        return ()

    band = max(_WORD_ALIGN_BAND, abs(m - n) + 4) if m * n > 900 else max(m, n) + 1
    inf = 10 ** 9
    dp: dict[tuple[int, int], int] = {(0, 0): 0}
    back: dict[tuple[int, int], tuple[tuple[int, int], _WordAlignOp]] = {}

    def _relax(prev_state: tuple[int, int], next_state: tuple[int, int], cost: int, op: _WordAlignOp) -> None:
        if abs(next_state[0] - next_state[1]) > band:
            return
        cur = dp.get(next_state, inf)
        if cost < cur:
            dp[next_state] = cost
            back[next_state] = (prev_state, op)

    for i in range(m + 1):
        j_lo = max(0, i - band)
        j_hi = min(n, i + band)
        for j in range(j_lo, j_hi + 1):
            base = dp.get((i, j))
            if base is None:
                continue

            if i < m and j < n:
                in_prog = (not final) and (j == n - 1) and (not has_trailing_ws)
                dist_11 = _word_edit_distance(target_words[i].text, typed_words[j].text, in_progress=in_prog)
                _relax(
                    (i, j),
                    (i + 1, j + 1),
                    base + dist_11 * 10,
                    _WordAlignOp("match", i, i + 1, j, j + 1),
                )

                # Accidental extra space inside target[i] -> typed[j] + typed[j+1].
                if j + 1 < n:
                    merged_typed = typed_words[j].text + typed_words[j + 1].text
                    split_prog = (not final) and (j + 1 == n - 1) and (not has_trailing_ws)
                    d_single = _word_edit_distance(target_words[i].text, typed_words[j].text, in_progress=False)
                    d_split = _word_edit_distance(target_words[i].text, merged_typed, in_progress=split_prog)
                    if d_split < d_single:
                        _relax(
                            (i, j),
                            (i + 1, j + 2),
                            base + d_split * 10 + _WORD_SPLIT_MERGE_PENALTY,
                            _WordAlignOp("split_typed", i, i + 1, j, j + 2),
                        )

                # Missing space between target[i] and target[i+1] -> typed[j].
                if i + 1 < m and len(typed_words[j].text) > len(target_words[i].text):
                    merged_target = target_words[i].text + target_words[i + 1].text
                    d_single = _word_edit_distance(target_words[i].text, typed_words[j].text, in_progress=False)
                    d_merge = _word_edit_distance(merged_target, typed_words[j].text, in_progress=in_prog)
                    if d_merge < d_single:
                        _relax(
                            (i, j),
                            (i + 2, j + 1),
                            base + d_merge * 10 + _WORD_SPLIT_MERGE_PENALTY,
                            _WordAlignOp("merge_target", i, i + 2, j, j + 1),
                        )

            if i < m:
                _relax(
                    (i, j),
                    (i + 1, j),
                    base + len(target_words[i].text) * 10 + _WORD_SKIP_PENALTY,
                    _WordAlignOp("skip_target", i, i + 1, j, j),
                )
            if j < n:
                _relax(
                    (i, j),
                    (i, j + 1),
                    base + len(typed_words[j].text) * 10 + _WORD_SKIP_PENALTY,
                    _WordAlignOp("skip_typed", i, i, j, j + 1),
                )

    if final:
        end_i = m
    else:
        candidates = [i for i in range(max(0, n - band), m + 1) if (i, n) in dp]
        if candidates:
            end_i = min(candidates, key=lambda idx: (dp[(idx, n)], m - idx))
        else:
            end_i = min(m, n)

    ops: list[_WordAlignOp] = []
    cur_state = (end_i, n)
    while cur_state != (0, 0):
        prev_state, op = back[cur_state]
        ops.append(op)
        cur_state = prev_state
    ops.reverse()
    return tuple(ops)


def evaluate_typing_state(target: str, typed: str, *, final: bool = False) -> TypingAlignmentResult:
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
    missing_target_words = target_count
    extra_typed_words = 0
    last_target_typed_len = 0

    if target_count == 0:
        statuses = _align_word(target_nfc, typed_nfc, in_progress=(not final))
        missing_target_words = 0
    elif typed_count == 0:
        if final:
            statuses = ["wrong"] * target_len
        elif target_words[0].start > 0:
            first_start = target_words[0].start
            statuses[:first_start] = _align_word(target_nfc[:first_start], typed_nfc, in_progress=True)
    else:
        ops = _align_word_sequences(
            target_words,
            typed_words,
            has_trailing_ws=has_trailing_ws,
            final=final,
        )
        matched_t_ranges: list[tuple[int, int, int, int]] = []
        skipped_target_indices: list[int] = []
        last_covered_t_end = 0

        for op in ops:
            if op.kind == "skip_typed":
                extra_typed_words += 1
                continue
            if op.kind == "skip_target":
                skipped_target_indices.append(op.t_start)
                statuses[target_words[op.t_start].start : target_words[op.t_start].end] = [
                    "wrong"
                ] * len(target_words[op.t_start].text)
                last_covered_t_end = max(last_covered_t_end, op.t_end)
                continue

            word_in_progress = (not final) and (op.p_end == typed_count) and (not has_trailing_ws)
            if op.kind == "match":
                t_w = target_words[op.t_start]
                piece = typed_words[op.p_start].text
                statuses[t_w.start : t_w.end] = _align_word(
                    t_w.text, piece, in_progress=word_in_progress,
                )
                if op.t_end == target_count:
                    last_target_typed_len = len(piece)
            elif op.kind == "split_typed":
                t_w = target_words[op.t_start]
                combined_typed = typed_words[op.p_start].text + typed_words[op.p_start + 1].text
                statuses[t_w.start : t_w.end] = _align_word(
                    t_w.text, combined_typed, in_progress=word_in_progress,
                )
                if op.t_end == target_count:
                    last_target_typed_len = len(combined_typed)
            elif op.kind == "merge_target":
                t_a = target_words[op.t_start]
                t_b = target_words[op.t_start + 1]
                piece = typed_words[op.p_start].text
                combined_statuses = _align_word(
                    t_a.text + t_b.text,
                    piece,
                    in_progress=word_in_progress,
                )
                split_at = len(t_a.text)
                statuses[t_a.start : t_a.end] = combined_statuses[:split_at]
                statuses[t_a.end : t_b.start] = ["wrong"] * (t_b.start - t_a.end)
                statuses[t_b.start : t_b.end] = combined_statuses[split_at:]
                if op.t_end == target_count:
                    last_target_typed_len = max(1, len(piece) - len(t_a.text))

            matched_t_ranges.append((op.t_start, op.t_end - 1, op.p_start, op.p_end - 1))
            last_covered_t_end = max(last_covered_t_end, op.t_end)

        missing_target_words = len(skipped_target_indices) + max(0, target_count - last_covered_t_end)
        if final and last_covered_t_end < target_count:
            for t_idx in range(last_covered_t_end, target_count):
                t_w = target_words[t_idx]
                statuses[t_w.start : t_w.end] = ["wrong"] * len(t_w.text)

        first_start = target_words[0].start
        if first_start > 0:
            lead_typed = typed_nfc[: typed_words[0].start]
            statuses[:first_start] = _align_word(
                target_nfc[:first_start], lead_typed, in_progress=False,
            )

        for idx_pair in range(len(matched_t_ranges)):
            t_first, t_last, _p_first, p_last = matched_t_ranges[idx_pair]
            if idx_pair + 1 < len(matched_t_ranges):
                next_t_first, _, next_p_first, _ = matched_t_ranges[idx_pair + 1]
                gap_start = target_words[t_last].end
                gap_end = target_words[next_t_first].start
                if next_t_first == t_last + 1:
                    typed_gap = typed_nfc[typed_words[p_last].end : typed_words[next_p_first].start]
                    statuses[gap_start:gap_end] = _align_word(
                        target_nfc[gap_start:gap_end], typed_gap, in_progress=False,
                    )
                else:
                    statuses[gap_start:gap_end] = ["wrong"] * (gap_end - gap_start)
            elif t_last + 1 < target_count:
                gap_start = target_words[t_last].end
                gap_end = target_words[t_last + 1].start
                if has_trailing_ws:
                    typed_gap = typed_nfc[typed_words[p_last].end :]
                    statuses[gap_start:gap_end] = _align_word(
                        target_nfc[gap_start:gap_end], typed_gap, in_progress=(not final),
                    )
                elif final:
                    statuses[gap_start:gap_end] = ["wrong"] * (gap_end - gap_start)

        tail_start = target_words[-1].end
        if tail_start < target_len:
            if last_covered_t_end == target_count and matched_t_ranges:
                last_p_idx = matched_t_ranges[-1][3]
                if last_p_idx + 1 < typed_count:
                    typed_tail = typed_nfc[typed_words[last_p_idx].end : typed_words[last_p_idx + 1].start]
                    statuses[tail_start:] = _align_word(
                        target_nfc[tail_start:], typed_tail, in_progress=False,
                    )
                elif has_trailing_ws:
                    typed_tail = typed_nfc[typed_words[last_p_idx].end :]
                    statuses[tail_start:] = _align_word(
                        target_nfc[tail_start:], typed_tail, in_progress=(not final),
                    )
            elif final:
                statuses[tail_start:] = ["wrong"] * (target_len - tail_start)

    correct_count = min(target_len, sum(1 for status in statuses if status == "correct"))
    can_finish, finish_issue = _check_finish_state(
        target_len=target_len,
        typed_len=typed_len,
        target_words=target_words,
        typed_words=typed_words,
        statuses=statuses,
        min_len=min_len,
        max_len=max_len,
        missing_target_words=missing_target_words,
        extra_typed_words=extra_typed_words,
        last_target_typed_len=last_target_typed_len,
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


def extract_char_mistakes(target: str, typed: str) -> tuple[tuple[str, int], ...]:
    """Return mistyped/missed non-whitespace NFC target characters sorted by frequency desc."""
    target_nfc = normalize_nfc(target)
    if not target_nfc:
        return ()
    state = evaluate_typing_state(target_nfc, typed, final=True)
    counts: dict[str, int] = {}
    for char, status in zip(target_nfc, state.statuses):
        if status == "wrong" and not char.isspace():
            counts[char] = counts.get(char, 0) + 1
    return tuple(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
