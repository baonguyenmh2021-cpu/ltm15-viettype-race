
"""
LTM15 - VietType Race.

Shared Data Transfer Objects (DTOs).
Reference: VTRP Protocol Specification v1.0.
Author: Nguyen

These models represent public protocol data.
Business rules and input validation are handled separately.
"""

from dataclasses import dataclass

from common.enums import (
    Role,
    ActivityState,
    Difficulty,
    RoomState,
    RaceState,
    ParticipantState,
)


# ==================================================
# 1. ONLINE USER
# ==================================================

@dataclass(frozen=True, slots=True)
class OnlineUser:
    """Public information about an online user."""

    session_id: str
    name: str
    role: Role
    activity: ActivityState

    def to_payload(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "name": self.name,
            "role": self.role.value,
            "activity": self.activity.value,
        }


# ==================================================
# 2. ROOM MEMBER
# ==================================================

@dataclass(frozen=True, slots=True)
class RoomMember:
    """Public information about a room member."""

    id: str
    name: str
    ready: bool

    def to_payload(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "ready": self.ready,
        }


# ==================================================
# 3. ROOM SNAPSHOT
# ==================================================

@dataclass(frozen=True, slots=True)
class RoomSnapshot:
    """Snapshot of the current room state."""

    room_id: str
    state: RoomState
    members: tuple[RoomMember, ...]
    host_id: str
    capacity: int
    difficulty: Difficulty
    room_name: str
    wait_remaining_ms: int | None = None

    def to_payload(self) -> dict[str, object]:
        return {
            "room_id": self.room_id,
            "state": self.state.value,
            "members": [
                member.to_payload()
                for member in self.members
            ],
            "host_id": self.host_id,
            "capacity": self.capacity,
            "difficulty": self.difficulty.value,
            "room_name": self.room_name,
            "wait_remaining_ms": self.wait_remaining_ms,
        }


# ==================================================
# 4. RACE PLAYER PROGRESS
# ==================================================

@dataclass(frozen=True, slots=True)
class RacePlayerProgress:
    """Progress of one race participant."""

    id: str
    name: str
    correct_chars: int
    progress: float
    status: ParticipantState

    def to_payload(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "correct_chars": self.correct_chars,
            "progress": self.progress,
            "status": self.status.value,
        }


# ==================================================
# 5. RACE SNAPSHOT
# ==================================================

@dataclass(frozen=True, slots=True)
class RaceSnapshot:
    """Progress snapshot of a multiplayer race."""

    race_id: str
    players: tuple[RacePlayerProgress, ...]

    def to_payload(self) -> dict[str, object]:
        return {
            "race_id": self.race_id,
            "players": [
                player.to_payload()
                for player in self.players
            ],
        }


# ==================================================
# 6. RACE RESULT ITEM
# ==================================================

@dataclass(frozen=True, slots=True)
class RaceResultItem:
    """Final result of one race participant."""

    id: str
    name: str
    rank: int | None
    wpm: float | None
    accuracy: float | None
    duration_ms: int | None
    status: ParticipantState

    def to_payload(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "rank": self.rank,
            "wpm": self.wpm,
            "accuracy": self.accuracy,
            "duration_ms": self.duration_ms,
            "status": self.status.value,
        }


# ==================================================
# 7. RACE RESULT SNAPSHOT
# ==================================================

@dataclass(frozen=True, slots=True)
class RaceResultSnapshot:
    """Final results of a multiplayer race."""

    race_id: str
    state: RaceState
    results: tuple[RaceResultItem, ...]

    def to_payload(self) -> dict[str, object]:
        return {
            "race_id": self.race_id,
            "state": self.state.value,
            "results": [
                result.to_payload()
                for result in self.results
            ],
        }
