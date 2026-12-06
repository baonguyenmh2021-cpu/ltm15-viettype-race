"""Immutable persistence job definitions for the database writer."""

from dataclasses import dataclass
from datetime import datetime

from common.enums import ParticipantState


@dataclass(frozen=True, slots=True)
class PlayerResultRecord:
    """One Player's immutable outcome within a finished race."""

    session_id: str
    account_id: int
    status: ParticipantState
    rank: int | None
    correct_chars: int | None
    duration_ns: int | None
    finished_at: datetime | None
    dnf_reason: str | None


@dataclass(frozen=True, slots=True)
class RacePersistenceJob:
    """Immutable transaction unit: one race plus all Player results."""

    job_id: str
    race_id: str
    text_version_id: str
    started_at: datetime
    ended_at: datetime
    participant_count: int
    end_reason: str
    player_results: tuple[PlayerResultRecord, ...]
    player_session_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PracticePersistenceJob:
    """Immutable transaction unit: one completed solo practice by a Player."""

    job_id: str
    practice_id: str
    account_id: int
    text_version_id: str
    correct_chars: int
    duration_ns: int
    started_at: datetime
    finished_at: datetime
    session_id: str
