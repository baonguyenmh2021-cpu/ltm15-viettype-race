"""Domain models for multiplayer races and text passages."""

from dataclasses import dataclass, field
from datetime import datetime

from common.constants import (
    EASY_MAX_CHARS,
    EASY_MIN_CHARS,
    HARD_MAX_CHARS,
    HARD_MIN_CHARS,
    MEDIUM_MAX_CHARS,
    MEDIUM_MIN_CHARS,
    RACE_TIMEOUT_SECONDS,
)
from common.enums import Difficulty, ParticipantState, RaceState, Role
from common.models import RacePlayerProgress, RaceResultItem, RaceResultSnapshot
from common.text_utils import normalize_nfc


_DIFFICULTY_BOUNDS = {
    Difficulty.EASY: (EASY_MIN_CHARS, EASY_MAX_CHARS),
    Difficulty.MEDIUM: (MEDIUM_MIN_CHARS, MEDIUM_MAX_CHARS),
    Difficulty.HARD: (HARD_MIN_CHARS, HARD_MAX_CHARS),
}


@dataclass(frozen=True, slots=True)
class TextPassage:
    """Immutable NFC-normalized Vietnamese typing passage."""

    text_version_id: str
    difficulty: Difficulty
    content: str
    char_count: int
    title: str = ""

    def __post_init__(self) -> None:
        normalized = normalize_nfc(self.content)
        if not normalized.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in normalized):
            raise ValueError("Text passage must be single-line non-empty text.")
        length = len(normalized)
        minimum, maximum = _DIFFICULTY_BOUNDS[self.difficulty]
        if not minimum <= length <= maximum:
            raise ValueError(
                f"Text length {length} outside {self.difficulty.value} bounds ({minimum}-{maximum})."
            )
        object.__setattr__(self, "content", normalized)
        object.__setattr__(self, "char_count", length)


@dataclass(slots=True)
class RaceParticipant:
    """Participant state within one multiplayer race."""

    session_id: str
    name: str
    role: Role = Role.GUEST
    account_id: int | None = None
    state: ParticipantState = ParticipantState.PENDING_START
    correct_chars: int = 0
    rank: int | None = None
    wpm: float | None = None
    accuracy: float | None = None
    duration_ms: int | None = None
    duration_ns: int | None = None
    finished_at_utc: datetime | None = None
    dnf_reason: str | None = None
    entitled: bool = True

    def to_progress(self, total_chars: int) -> RacePlayerProgress:
        progress = 100.0 if self.state is ParticipantState.COMPLETED else (
            round((100.0 * self.correct_chars) / total_chars, 2) if total_chars > 0 else 0.0
        )
        return RacePlayerProgress(
            id=self.session_id,
            name=self.name,
            correct_chars=self.correct_chars,
            progress=progress,
            status=self.state,
        )

    def to_result_item(self) -> RaceResultItem:
        return RaceResultItem(
            id=self.session_id,
            name=self.name,
            rank=self.rank,
            wpm=self.wpm,
            accuracy=self.accuracy,
            duration_ms=self.duration_ms,
            status=self.state,
        )


@dataclass(slots=True)
class RaceSession:
    """Coordinator-owned state of a single race instance."""

    race_id: str
    room_id: str
    state: RaceState
    generation: int
    text: TextPassage
    countdown_remaining: int
    time_limit_seconds: int = RACE_TIMEOUT_SECONDS
    go_at_ns: int | None = None
    started_at_utc: datetime | None = None
    ended_at_utc: datetime | None = None
    end_reason: str | None = None
    next_rank: int = 1
    participants: dict[str, RaceParticipant] = field(default_factory=dict)

    def to_result_snapshot(self) -> RaceResultSnapshot:
        ordered = sorted(
            self.participants.values(),
            key=lambda p: (
                0 if p.state is ParticipantState.COMPLETED else 1,
                p.rank if p.rank is not None else 99,
            ),
        )
        return RaceResultSnapshot(
            race_id=self.race_id,
            state=self.state,
            results=tuple(participant.to_result_item() for participant in ordered),
        )
