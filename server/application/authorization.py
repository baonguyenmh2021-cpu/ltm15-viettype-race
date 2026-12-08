"""LTM15 - VietType Race: N05.5 authorization foundation.
Author: Nguyen

References: VTRP v1.0 tables C-01..C-42, connection/activity FSM;
SRS NFR-09, BR-09, BR-71..73, DEC-24. Policy remains a design baseline.
Only trusted, coordinator-owned registry adapters may supply snapshots.
This guard checks command eligibility, not passwords, database ownership,
timing/scoring, room admission, or persistence. No blocking I/O is allowed.
Authorization selects an error code and leaves wire encoding to the publisher.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from common.commands import ClientCommand as C
from common.enums import (
    ActivityState as A, ConnectionState as S, ParticipantState as P,
    PracticeState as Q, Role as R, RoomState as W,
)
from common.error_codes import DraftErrorCode as E
from common.validators import is_identifier
from server.application.command_dispatcher import (
    CommandContext, CommandRejected, DispatchContractError,
)


@dataclass(frozen=True, slots=True)
class AuthorizationSnapshot:
    """Detached, server-derived view of one connection and its current session.

    None means absent, never permission. A room snapshot proves current
    membership only when built from authoritative room/session registries.
    Participant/practice state must be obtained from the relevant engine.
    Do not construct this object from client-supplied role or identity fields.
    """

    connection_id: str
    connection_state: S
    role: R | None = None
    activity: A | None = None
    session_id: str | None = None
    room_id: str | None = None
    room_state: W | None = None
    is_host: bool = False
    race_id: str | None = None
    participant_state: P | None = None
    practice_id: str | None = None
    practice_state: Q | None = None
    pending_ping_id: str | None = None

    def __post_init__(self) -> None:
        if not is_identifier(self.connection_id):
            raise ValueError("Invalid connection_id.")
        for name in ("session_id", "room_id", "race_id", "practice_id", "pending_ping_id"):
            value = getattr(self, name)
            if value is not None and not is_identifier(value):
                raise ValueError(f"Invalid {name}.")
        if type(self.connection_state) is not S or type(self.is_host) is not bool:
            raise ValueError("Invalid connection state or host flag.")
        for value, enum_type in ((self.role, R), (self.activity, A),
                                 (self.room_state, W), (self.participant_state, P),
                                 (self.practice_state, Q)):
            if value is not None and type(value) is not enum_type:
                raise ValueError("Expected a shared enum value.")
        if self.connection_state is S.AUTHENTICATED:
            if self.role is None or self.activity is None or self.session_id is None:
                raise ValueError("Authenticated connection requires a session, role and activity.")
            if (self.role is R.ADMIN) != (self.activity is A.ADMIN_DASHBOARD):
                raise ValueError("Admin and participant activities are exclusive.")
        elif any(v is not None for v in (self.role, self.activity, self.session_id)):
            raise ValueError("Unauthenticated connection cannot carry session identity.")
        if self.activity is A.IN_ROOM:
            if self.room_id is None or self.room_state is None:
                raise ValueError("Room membership requires room identity and state.")
            if self.participant_state is not None and self.race_id is None:
                raise ValueError("Participant state requires a race identity.")
        elif self.is_host or any(v is not None for v in (
                self.room_id, self.room_state, self.race_id, self.participant_state)):
            raise ValueError("Room context requires IN_ROOM activity.")
        if self.activity is A.IN_PRACTICE:
            if self.practice_id is None or self.practice_state is None:
                raise ValueError("Practice activity requires practice identity and state.")
        elif self.practice_id is not None or self.practice_state is not None:
            raise ValueError("Practice context requires IN_PRACTICE activity.")
        if self.pending_ping_id is not None and self.connection_state not in (S.CONNECTED, S.AUTHENTICATED):
            raise ValueError("Heartbeat requires completed HELLO.")


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    states: frozenset[S]
    roles: frozenset[R] = frozenset()
    activities: frozenset[A] = frozenset()


_PARTICIPANTS = frozenset({R.GUEST, R.PLAYER})
_ALL_ROLES = frozenset(R)
_AUTHENTICATED = frozenset({S.AUTHENTICATED})
_PARTICIPANT = CommandPolicy(_AUTHENTICATED, _PARTICIPANTS)
_PLAYER = CommandPolicy(_AUTHENTICATED, frozenset({R.PLAYER}))
_ADMIN = CommandPolicy(_AUTHENTICATED, frozenset({R.ADMIN}), frozenset({A.ADMIN_DASHBOARD}))
_AUTH = CommandPolicy(_AUTHENTICATED, _ALL_ROLES)
_LOBBY = CommandPolicy(_AUTHENTICATED, _PARTICIPANTS, frozenset({A.LOBBY}))
_ROOM = CommandPolicy(_AUTHENTICATED, _PARTICIPANTS, frozenset({A.IN_ROOM}))
_PRACTICE = CommandPolicy(_AUTHENTICATED, _PARTICIPANTS, frozenset({A.IN_PRACTICE}))

# Explicit VTRP command coverage; no implicit role inheritance for Admin.
def _build_policies() -> Mapping[C, CommandPolicy]:
    groups = (
        (CommandPolicy(frozenset({S.NEGOTIATING})), (C.HELLO,)),
        (CommandPolicy(frozenset({S.CONNECTED})), (C.REGISTER, C.LOGIN, C.GUEST)),
        (CommandPolicy(frozenset({S.NEGOTIATING, S.CONNECTED, S.AUTHENTICATED})), (C.QUIT,)),
        (CommandPolicy(frozenset({S.CONNECTED, S.AUTHENTICATED})), (C.PONG,)),
        (_AUTH, (C.LOGOUT, C.GET_LEADERBOARD)),
        (_PLAYER, (C.GET_PROFILE, C.CHANGE_PASSWORD, C.GET_HISTORY, C.GET_RACE_DETAIL,
                   C.GET_RECORDS, C.GET_PERFORMANCE, C.GET_PRACTICE_HISTORY)),
        (CommandPolicy(_AUTHENTICATED, frozenset({R.PLAYER}), frozenset({A.LOBBY})), (C.UPDATE_PROFILE,)),
        (_PARTICIPANT, (C.LIST_ONLINE, C.LIST_ROOMS, C.CHAT_PRIVATE, C.CHAT_GLOBAL)),
        (_LOBBY, (C.CREATE, C.JOIN, C.PRACTICE_START)),
        (_ROOM, (C.LEAVE, C.GET_ROOM, C.SET_DIFFICULTY, C.READY, C.UNREADY,
                 C.REPLAY, C.PROGRESS, C.FINISH, C.GET_RESULT, C.CHAT_ROOM)),
        (_ADMIN, (C.LIST_TEXTS, C.GET_TEXT, C.ADD_TEXT, C.UPDATE_TEXT, C.SET_TEXT_STATUS,
                  C.GET_STATS, C.LIST_ACCOUNTS, C.SET_ACCOUNT_STATUS)),
        (_PRACTICE, (C.PRACTICE_FINISH, C.PRACTICE_CANCEL)),
    )
    result = {}
    for policy, commands in groups:
        for command in commands:
            if command in result:
                raise RuntimeError("Duplicate authorization policy.")
            result[command] = policy
    if set(result) != set(C):
        raise RuntimeError("Authorization policy coverage is incomplete.")
    return MappingProxyType(result)


COMMAND_POLICIES: Final = _build_policies()

_ROOM_TARGET = frozenset({C.LEAVE, C.GET_ROOM, C.SET_DIFFICULTY, C.READY,
                          C.UNREADY, C.REPLAY, C.CHAT_ROOM})
_WAITING_ONLY = frozenset({C.SET_DIFFICULTY, C.READY, C.UNREADY})
_HOST_ONLY = frozenset({C.SET_DIFFICULTY, C.REPLAY})


def _reject(code: E) -> None:
    raise CommandRejected(code)


def _chat_available(snapshot: AuthorizationSnapshot) -> bool:
    # Conservative draft in protocol section 2.5: also block countdown and
    # solo, including completed participants waiting for the race to end.
    return (snapshot.connection_state is S.AUTHENTICATED
            and snapshot.role in _PARTICIPANTS
            and (snapshot.activity is A.LOBBY or
                 (snapshot.activity is A.IN_ROOM and snapshot.room_state in (W.WAITING, W.FINISHED))))


ConnectionLookup = Callable[[str], AuthorizationSnapshot | None]
SessionLookup = Callable[[str], AuthorizationSnapshot | None]


class AuthorizationService:
    """Dispatcher guard: authorize(context) returns None or raises CommandRejected.

    Read fresh server state on every command. Lookup adapters must be short,
    nonblocking and executed on the coordinator owner thread. No permission
    cache. Malformed registry snapshots are integration failures, not allows.
    Authorization must be repeated for async completion before applying effects
    (N05.7/N06), using the relevant job/session generation contract.
    """

    def __init__(self, lookup_connection: ConnectionLookup, *,
                 lookup_session: SessionLookup, assert_owner: Callable[[], None]) -> None:
        if not all(callable(fn) for fn in (lookup_connection, lookup_session, assert_owner)):
            raise ValueError("Connection lookup, session lookup and owner guard are required.")
        self._lookup_connection = lookup_connection
        self._lookup_session = lookup_session
        self._assert_owner = assert_owner

    def authorize(self, context: CommandContext) -> None:
        self._assert_owner()
        if type(context) is not CommandContext or type(context.command) is not C:
            raise DispatchContractError("Expected a trusted CommandContext.")
        snapshot = self._lookup_connection(context.connection_id)
        if snapshot is None:
            _reject(E.INVALID_STATE)
        if type(snapshot) is not AuthorizationSnapshot or snapshot.connection_id != context.connection_id:
            raise DispatchContractError("Connection lookup returned inconsistent identity.")
        command = context.command
        policy = COMMAND_POLICIES[command]
        if snapshot.connection_state not in policy.states:
            if snapshot.connection_state is S.CONNECTED and policy.states == _AUTHENTICATED:
                _reject(E.UNAUTHENTICATED)
            _reject(E.INVALID_STATE)
        if policy.roles and snapshot.role not in policy.roles:
            _reject(E.FORBIDDEN)
        if policy.activities and snapshot.activity not in policy.activities:
            _reject(E.INVALID_STATE)

        body = context.payload.body
        if command is C.PONG:
            if snapshot.pending_ping_id is None or body.get("ping_id") != snapshot.pending_ping_id:
                _reject(E.INVALID_STATE)

        if command in _ROOM_TARGET and body.get("room_id") != snapshot.room_id:
            _reject(E.NOT_IN_ROOM)
        if command in _HOST_ONLY and not snapshot.is_host:
            _reject(E.NOT_ROOM_HOST)
        if command in _WAITING_ONLY and snapshot.room_state is not W.WAITING:
            _reject(E.INVALID_STATE)
        if command is C.REPLAY and snapshot.room_state is not W.FINISHED:
            _reject(E.INVALID_STATE)
        if command is C.CHAT_ROOM and snapshot.room_state not in (W.WAITING, W.FINISHED):
            _reject(E.CHAT_DISABLED)

        if command in (C.PROGRESS, C.FINISH, C.GET_RESULT):
            if snapshot.race_id is None or body.get("race_id") != snapshot.race_id:
                _reject(E.INVALID_RACE_ID)
            if command is C.GET_RESULT:
                # Current finished race only; historical access belongs to
                # GET_RACE_DETAIL (Player). Service still verifies entitlement.
                if snapshot.room_state is not W.FINISHED:
                    _reject(E.RESULT_NOT_READY)
                if snapshot.participant_state not in (P.COMPLETED, P.DNF):
                    _reject(E.FORBIDDEN)
            else:
                if snapshot.participant_state is P.COMPLETED:
                    _reject(E.ALREADY_FINISHED)
                if snapshot.participant_state is P.DNF:
                    _reject(E.PARTICIPANT_DNF)
                if snapshot.room_state is not W.RACING or snapshot.participant_state is not P.RACING:
                    _reject(E.INVALID_STATE)

        if command in (C.PRACTICE_FINISH, C.PRACTICE_CANCEL):
            if body.get("practice_id") != snapshot.practice_id:
                _reject(E.INVALID_PRACTICE_ID)
            if snapshot.practice_state is Q.COMPLETED:
                _reject(E.PRACTICE_ALREADY_FINISHED)
            if snapshot.practice_state is Q.EXPIRED:
                _reject(E.PRACTICE_TIMEOUT)
            permitted = (Q.PRACTICING,) if command is C.PRACTICE_FINISH else (Q.COUNTDOWN, Q.PRACTICING)
            if snapshot.practice_state not in permitted:
                _reject(E.INVALID_STATE)

        if command is C.CHAT_GLOBAL:
            if not _chat_available(snapshot):
                _reject(E.CHAT_DISABLED)

        if command is C.CHAT_PRIVATE:
            if not _chat_available(snapshot):
                _reject(E.CHAT_DISABLED)
            recipient_id = body.get("recipient_id")
            recipient = self._lookup_session(recipient_id)
            if recipient is None:
                _reject(E.RECIPIENT_OFFLINE)
            if type(recipient) is not AuthorizationSnapshot:
                raise DispatchContractError("Session lookup returned an invalid snapshot.")
            if recipient.connection_state is not S.AUTHENTICATED:
                _reject(E.RECIPIENT_OFFLINE)
            if recipient.session_id != recipient_id:
                raise DispatchContractError("Session lookup returned inconsistent identity.")
            if not _chat_available(recipient):
                _reject(E.CHAT_DISABLED)

        # Explicit success: Dispatcher requires None, not True.
        return None
