"""Shared Unicode NFC normalization and character comparison utilities."""

import unicodedata

from common.constants import UNICODE_NORMALIZATION_FORM


def normalize_nfc(text: str) -> str:
    """Normalize text to Unicode NFC without removing diacritics."""
    return unicodedata.normalize(UNICODE_NORMALIZATION_FORM, text)


def count_correct_chars(target: str, typed: str) -> int:
    """Count matching code points by position after NFC normalization."""
    target_nfc = normalize_nfc(target)
    typed_nfc = normalize_nfc(typed)
    return sum(1 for expected, actual in zip(target_nfc, typed_nfc) if expected == actual)


def evaluate_characters(
    target: str, typed: str,
) -> tuple[tuple[str, ...], int, int, int]:
    """Return per-position status ('correct'/'wrong'/'pending') and NFC lengths."""
    target_nfc = normalize_nfc(target)
    typed_nfc = normalize_nfc(typed)
    target_len = len(target_nfc)
    typed_len = len(typed_nfc)
    statuses: list[str] = []
    correct_count = 0
    for index, expected in enumerate(target_nfc):
        if index >= typed_len:
            statuses.append("pending")
        elif typed_nfc[index] == expected:
            statuses.append("correct")
            correct_count += 1
        else:
            statuses.append("wrong")
    return tuple(statuses), correct_count, typed_len, target_len
