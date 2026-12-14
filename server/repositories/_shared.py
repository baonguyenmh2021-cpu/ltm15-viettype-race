"""Shared domain helpers and file/performance logic for PostgreSQL and SQLite repositories."""

import hashlib
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path

from common.constants import (
    EASY_MAX_CHARS,
    EASY_MIN_CHARS,
    HARD_MAX_CHARS,
    HARD_MIN_CHARS,
    MEDIUM_MAX_CHARS,
    MEDIUM_MIN_CHARS,
)
from common.enums import Difficulty, ParticipantState
from common.text_utils import normalize_nfc


VIETNAM_TZ = timezone(timedelta(hours=7))

ADMIN_TEXT_BOUNDS = {
    Difficulty.EASY: (EASY_MIN_CHARS, EASY_MAX_CHARS),
    Difficulty.MEDIUM: (MEDIUM_MIN_CHARS, MEDIUM_MAX_CHARS),
    Difficulty.HARD: (HARD_MIN_CHARS, HARD_MAX_CHARS),
}


class RaceStoreUnavailable(RuntimeError):
    """Database backend could not complete a race/text database operation."""


class RaceConstraintViolation(RuntimeError):
    """A race persistence operation violated a database constraint."""


class InvalidTextLengthError(ValueError):
    """Text content length is outside bounds for its difficulty."""


class TextVersionConflictError(RuntimeError):
    """Optimistic lock check failed for UPDATE_TEXT."""


class FileStorageError(RuntimeError):
    """Typing text file could not be read or written."""


class ChecksumMismatchError(RuntimeError):
    """Stored typing text file SHA-256 does not match DB metadata."""


def parse_utc_datetime(value: datetime | str) -> datetime:
    """Parse a stored UTC timestamp string or timezone-aware datetime."""
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    text = value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def iso_utc(value: datetime | str | None) -> str | None:
    """Format a datetime or ISO string as UTC ISO-8601 with trailing Z."""
    if value is None:
        return None
    if isinstance(value, str):
        return parse_utc_datetime(value).isoformat().replace("+00:00", "Z")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def iso_utc_fixed(value: datetime | str) -> str:
    """Format UTC timestamp with fixed 6 fractional digits for SQLite text ordering."""
    return parse_utc_datetime(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def vietnam_week_bounds(week_start: str) -> tuple[datetime, datetime, str]:
    """Return [start_utc, end_utc) and week_end_exclusive ISO date for Asia/Ho_Chi_Minh."""
    start_date = date.fromisoformat(week_start)
    start_local = datetime.combine(start_date, time.min, tzinfo=VIETNAM_TZ)
    end_local = start_local + timedelta(days=7)
    return start_local.astimezone(UTC), end_local.astimezone(UTC), end_local.date().isoformat()


def vietnam_date_range_bounds(from_date: str, to_date: str) -> tuple[datetime, datetime]:
    """Return inclusive [start_utc, end_utc_exclusive) for YYYY-MM-DD..YYYY-MM-DD (UTC+7)."""
    start_d = date.fromisoformat(from_date)
    end_d = date.fromisoformat(to_date)
    if start_d > end_d:
        raise ValueError("from_date must not exceed to_date")
    start_local = datetime.combine(start_d, time.min, tzinfo=VIETNAM_TZ)
    end_local = datetime.combine(end_d + timedelta(days=1), time.min, tzinfo=VIETNAM_TZ)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def validate_text_length(content: str, difficulty: Difficulty) -> tuple[str, int]:
    """Normalize text content to NFC and enforce difficulty character bounds."""
    normalized = normalize_nfc(content)
    length = len(normalized)
    low, high = ADMIN_TEXT_BOUNDS[difficulty]
    if not low <= length <= high:
        raise InvalidTextLengthError(
            f"Text length {length} outside {difficulty.value} bounds ({low}-{high})."
        )
    return normalized, length


def write_text_version_file(
    texts_dir: Path,
    text_version_id: str,
    content_nfc: str,
) -> tuple[str, str]:
    """Atomically write UTF-8 NFC text version content and return (rel_path, sha256)."""
    rel_path = f"{text_version_id}.txt"
    raw_bytes = content_nfc.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    try:
        texts_dir.mkdir(parents=True, exist_ok=True)
        target_file = texts_dir / rel_path
        tmp_file = texts_dir / f".{rel_path}.tmp"
        tmp_file.write_bytes(raw_bytes)
        tmp_file.replace(target_file)
    except OSError:
        raise FileStorageError("Unable to persist typing text content file.") from None
    return rel_path, digest


def read_verified_text_file(texts_dir: Path, rel_path: str, expected_hash: str) -> str:
    """Read a stored text version file and verify its SHA-256 digest."""
    file_path = texts_dir / rel_path
    try:
        raw_bytes = file_path.read_bytes()
    except OSError:
        raise FileStorageError("Typing text file is missing or unreadable.") from None
    if hashlib.sha256(raw_bytes).hexdigest() != expected_hash:
        raise ChecksumMismatchError("Typing text file checksum mismatch.")
    return raw_bytes.decode("utf-8")


def format_ghost_rows(rows: Iterable[tuple[object, ...]]) -> dict[str, dict[str, object]]:
    """Convert raw solo best rows into solo ghost payload dicts keyed by text_version_id."""
    ghosts: dict[str, dict[str, object]] = {}
    for row in rows:
        total_chars = int(row[1])
        correct_chars = int(row[2])
        duration_ns = int(row[3])
        wpm = round((12_000_000_000.0 * correct_chars) / duration_ns, 2)
        accuracy = round((100.0 * correct_chars) / total_chars, 2)
        ghosts[str(row[0])] = {
            "correct_chars": correct_chars,
            "duration_ns": duration_ns,
            "duration_ms": max(1, round(duration_ns / 1_000_000)),
            "wpm": wpm,
            "accuracy": accuracy,
        }
    return ghosts


def format_practice_history_rows(rows: Iterable[tuple[object, ...]]) -> list[dict[str, object]]:
    """Convert raw solo_results rows into paginated practice history entries."""
    entries: list[dict[str, object]] = []
    for row in rows:
        total_chars = int(row[3])
        correct_chars = int(row[4])
        duration_ns = int(row[5])
        wpm = round((12_000_000_000.0 * correct_chars) / duration_ns, 2)
        accuracy = round((100.0 * correct_chars) / total_chars, 2)
        entries.append({
            "practice_id": row[0],
            "title": row[1],
            "difficulty": row[2],
            "total_chars": total_chars,
            "correct_chars": correct_chars,
            "wpm": wpm,
            "accuracy": accuracy,
            "duration_ms": max(1, round(duration_ns / 1_000_000)),
            "started_at": iso_utc(row[6]),
            "finished_at": iso_utc(row[7]),
        })
    return entries


def build_performance_summary(
    rows: Iterable[tuple[datetime | str, str, object, object]],
    *,
    from_date: str,
    to_date: str,
) -> dict[str, object]:
    """Aggregate Player WPM, accuracy, completion, and UTC+7 daily time-series."""
    total_races = 0
    completed_wpms: list[float] = []
    completed_accs: list[float] = []
    by_day: dict[str, dict[str, object]] = {}
    for ended_at, status, wpm, acc in rows:
        total_races += 1
        local_day = parse_utc_datetime(ended_at).astimezone(VIETNAM_TZ).date().isoformat()
        bucket = by_day.setdefault(
            local_day,
            {"races": 0, "completed": 0, "wpms": [], "accs": []},
        )
        bucket["races"] += 1
        if status == ParticipantState.COMPLETED.value and wpm is not None and acc is not None:
            w = float(wpm)
            a = float(acc)
            completed_wpms.append(w)
            completed_accs.append(a)
            bucket["completed"] += 1
            bucket["wpms"].append(w)
            bucket["accs"].append(a)

    daily_series = []
    for day_iso in sorted(by_day):
        bucket = by_day[day_iso]
        wpms: list[float] = bucket["wpms"]
        accs: list[float] = bucket["accs"]
        daily_series.append({
            "date": day_iso,
            "races": bucket["races"],
            "completed": bucket["completed"],
            "avg_wpm": round(sum(wpms) / len(wpms), 2) if wpms else None,
            "avg_accuracy": round(sum(accs) / len(accs), 2) if accs else None,
        })

    completed_count = len(completed_wpms)
    return {
        "from_date": from_date,
        "to_date": to_date,
        "total_races": total_races,
        "completed_races": completed_count,
        "dnf_races": total_races - completed_count,
        "avg_wpm": round(sum(completed_wpms) / completed_count, 2) if completed_count else None,
        "best_wpm": round(max(completed_wpms), 2) if completed_count else None,
        "avg_accuracy": round(sum(completed_accs) / completed_count, 2) if completed_count else None,
        "daily_series": daily_series,
    }
