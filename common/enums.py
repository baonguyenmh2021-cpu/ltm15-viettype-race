
"""
LTM15 - VietType Race.

Shared domain enumerations and state definitions.
Reference: VTRP Protocol Specification v1.0, Section 5.
Author: Nguyen
"""

from enum import StrEnum, unique
from typing import Final


# ==================================================
# 1. USER ROLES
# ==================================================

@unique
class Role(StrEnum):
    """Application user roles."""

    GUEST = "GUEST"
    PLAYER = "PLAYER"
    ADMIN = "ADMIN"


# ==================================================
# 2. ROOM TYPES
# ==================================================

@unique
class RoomType(StrEnum):
    """Room visibility and access type."""

    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"


# ==================================================
# 3. TEXT DIFFICULTY
# ==================================================

@unique
class Difficulty(StrEnum):
    """Typing text difficulty levels."""

    EASY = "EASY"
    MEDIUM = "MEDIUM"
    HARD = "HARD"


# ==================================================
# 4. CONNECTION STATE
# ==================================================

@unique
class ConnectionState(StrEnum):
    """Logical connection and authentication state."""

    DISCONNECTED = "DISCONNECTED"
    NEGOTIATING = "NEGOTIATING"
    CONNECTED = "CONNECTED"
    AUTHENTICATED = "AUTHENTICATED"


# ==================================================
# 5. USER ACTIVITY STATE
# ==================================================

@unique
class ActivityState(StrEnum):
    """Activity of an authenticated user."""

    LOBBY = "LOBBY"
    IN_ROOM = "IN_ROOM"
    IN_PRACTICE = "IN_PRACTICE"
    ADMIN_DASHBOARD = "ADMIN_DASHBOARD"


# ==================================================
# 6. ROOM STATE
# ==================================================

@unique
class RoomState(StrEnum):
    """Lifecycle of an existing race room."""

    WAITING = "WAITING"
    COUNTDOWN = "COUNTDOWN"
    RACING = "RACING"
    FINISHED = "FINISHED"


# ==================================================
# 7. RACE STATE
# ==================================================

@unique
class RaceState(StrEnum):
    """Lifecycle of an individual race."""

    COUNTDOWN = "COUNTDOWN"
    RACING = "RACING"
    FINISHED = "FINISHED"
    CANCELLED = "CANCELLED"


# ==================================================
# 8. PARTICIPANT STATE
# ==================================================

@unique
class ParticipantState(StrEnum):
    """State of a participant within a race."""

    PENDING_START = "PENDING_START"
    RACING = "RACING"
    COMPLETED = "COMPLETED"
    DNF = "DNF"


# ==================================================
# 9. PRACTICE STATE
# ==================================================

@unique
class PracticeState(StrEnum):
    """Lifecycle of a solo practice session."""

    IDLE = "IDLE"
    COUNTDOWN = "COUNTDOWN"
    PRACTICING = "PRACTICING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


# ==================================================
# 10. PERSISTENCE STATE
# ==================================================

@unique
class PersistenceState(StrEnum):
    """Persistence status of a result."""

    PENDING = "PENDING"
    SAVED = "SAVED"
    FAILED = "FAILED"


# ==================================================
# 11. ROLE CLASSIFICATION
# ==================================================

PARTICIPANT_ROLES: Final[frozenset[Role]] = frozenset({
    Role.GUEST,
    Role.PLAYER,
})


# ==================================================
# 12. TERMINAL STATES
# ==================================================

TERMINAL_RACE_STATES: Final[frozenset[RaceState]] = (
    frozenset({
        RaceState.FINISHED,
        RaceState.CANCELLED,
    })
)

TERMINAL_PARTICIPANT_STATES: Final[
    frozenset[ParticipantState]
] = frozenset({
    ParticipantState.COMPLETED,
    ParticipantState.DNF,
})

TERMINAL_PRACTICE_STATES: Final[
    frozenset[PracticeState]
] = frozenset({
    PracticeState.COMPLETED,
    PracticeState.CANCELLED,
    PracticeState.EXPIRED,
})

TERMINAL_PERSISTENCE_STATES: Final[
    frozenset[PersistenceState]
] = frozenset({
    PersistenceState.SAVED,
    PersistenceState.FAILED,
})
