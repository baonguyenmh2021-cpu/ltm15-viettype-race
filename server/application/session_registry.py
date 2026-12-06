"""Coordinator-owned registry for VTRP connections and active sessions."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import uuid4

from common.enums import ActivityState, ConnectionState, PARTICIPANT_ROLES, Role
from common.error_codes import ErrorCode
from common.validators import NICKNAME, canonical_name
from server.application.authorization import AuthorizationSnapshot
from server.application.command_dispatcher import CommandRejected, DispatchContractError


@dataclass(frozen=True, slots=True)
class _ConnectionEntry:
    authorization: AuthorizationSnapshot
    player_id: int | None = None
    nickname_key: str | None = None
    display_name: str | None = None


class SessionRegistry:
    """Maintain connection and session identity on the coordinator thread.

    The caller validates the HELLO version and verifies account credentials
    before asking the registry to change state. Account IDs and roles must
    come from trusted server code. Session IDs identify active sessions.
    """

    def __init__(self, *, assert_owner: Callable[[], None]) -> None:
        if not callable(assert_owner):
            raise TypeError("Session registry requires a coordinator owner guard.")
        self._assert_owner = assert_owner
        self._connections: dict[str, _ConnectionEntry] = {}
        self._by_session: dict[str, str] = {}
        self._active_players: set[int] = set()
        self._active_nicknames: set[str] = set()

    def lookup_connection(self, connection_id: str) -> AuthorizationSnapshot | None:
        """Return the snapshot used to check command eligibility."""
        self._assert_owner()
        entry = self._connections.get(connection_id)
        return entry.authorization if entry is not None else None

    def lookup_session(self, session_id: str) -> AuthorizationSnapshot | None:
        """Return the snapshot for an active session."""
        self._assert_owner()
        connection_id = self._by_session.get(session_id)
        if connection_id is None:
            return None
        return self._connections[connection_id].authorization

    def display_name(self, connection_id: str) -> str | None:
        self._assert_owner()
        return self._connections[connection_id].display_name

    def update_display_name(self, connection_id: str, display_name: str) -> None:
        """Update the cached display name for an active connection."""
        self._assert_owner()
        entry = self._connections.get(connection_id)
        if entry is not None and entry.authorization.connection_state is ConnectionState.AUTHENTICATED:
            self._connections[connection_id] = replace(entry, display_name=display_name)

    def active_participants(self) -> tuple[tuple[str, str, str, Role], ...]:
        """Return (connection_id, session_id, display_name, role) for active participants."""
        self._assert_owner()
        participants: list[tuple[str, str, str, Role]] = []
        for connection_id, entry in self._connections.items():
            auth = entry.authorization
            if (
                auth.connection_state is ConnectionState.AUTHENTICATED
                and auth.session_id is not None
                and auth.role in PARTICIPANT_ROLES
            ):
                participants.append((
                    connection_id,
                    auth.session_id,
                    entry.display_name or "",
                    auth.role,
                ))
        return tuple(participants)

    def find_participant_session(self, session_id: str) -> tuple[str, str, Role] | None:
        """Look up (connection_id, display_name, role) for an active participant session."""
        self._assert_owner()
        connection_id = self._by_session.get(session_id)
        if connection_id is None:
            return None
        entry = self._connections.get(connection_id)
        if entry is None:
            return None
        auth = entry.authorization
        if auth.connection_state is not ConnectionState.AUTHENTICATED or auth.role not in PARTICIPANT_ROLES:
            return None
        return (connection_id, entry.display_name or "", auth.role)

    def connection_for_player(self, player_id: int) -> str | None:
        """Return active connection_id for an authenticated player_id, if any."""
        self._assert_owner()
        for connection_id, entry in self._connections.items():
            if (
                entry.player_id == player_id
                and entry.authorization.connection_state is ConnectionState.AUTHENTICATED
            ):
                return connection_id
        return None

    def stats_snapshot(self) -> tuple[int, int]:
        """Return (connected_clients, authenticated_sessions)."""
        self._assert_owner()
        total = len(self._connections)
        authed = sum(
            1 for entry in self._connections.values()
            if entry.authorization.connection_state is ConnectionState.AUTHENTICATED
        )
        return (total, authed)

    def account_id_for_session(self, session_id: str) -> int | None:
        self._assert_owner()
        connection_id = self._by_session.get(session_id)
        if connection_id is None:
            return None
        return self._connections[connection_id].player_id

    def guest_name_active(self, nickname: str) -> bool:
        self._assert_owner()
        return canonical_name(nickname) in self._active_nicknames

    def connected(self, connection_id: str) -> AuthorizationSnapshot:
        """Record a TCP connection before it processes HELLO."""
        self._assert_owner()
        if connection_id in self._connections:
            raise DispatchContractError("Connection is already registered.")
        snapshot = AuthorizationSnapshot(connection_id, ConnectionState.NEGOTIATING)
        self._connections[connection_id] = _ConnectionEntry(snapshot)
        return snapshot

    def _require(self, connection_id: str, state: ConnectionState) -> _ConnectionEntry:
        entry = self._connections.get(connection_id)
        if entry is None or entry.authorization.connection_state is not state:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        return entry

    def complete_hello(self, connection_id: str) -> AuthorizationSnapshot:
        """Record a successful version negotiation."""
        self._assert_owner()
        entry = self._require(connection_id, ConnectionState.NEGOTIATING)
        snapshot = replace(entry.authorization, connection_state=ConnectionState.CONNECTED)
        self._connections[connection_id] = _ConnectionEntry(snapshot)
        return snapshot

    def set_pending_ping(self, connection_id: str, ping_id: str | None) -> None:
        """Update the expected PONG while preserving the connection's session."""
        self._assert_owner()
        entry = self._connections[connection_id]
        snapshot = replace(entry.authorization, pending_ping_id=ping_id)
        self._connections[connection_id] = replace(entry, authorization=snapshot)

    def open_session(
        self, connection_id: str, *, role: Role, player_id: int | None = None,
        nickname: str | None = None, display_name: str | None = None,
    ) -> AuthorizationSnapshot:
        """Attach a Guest or verified account to a negotiated connection."""
        self._assert_owner()
        entry = self._require(connection_id, ConnectionState.CONNECTED)
        if type(role) is not Role:
            raise ValueError("Expected a server-derived Role.")
        if role is Role.GUEST:
            if player_id is not None:
                raise ValueError("Guest sessions cannot carry a player ID.")
        elif type(player_id) is not int or player_id < 1:
            raise ValueError("Account sessions require a positive player ID.")

        nickname_key = None
        if nickname is not None:
            if role is not Role.GUEST or not NICKNAME.check(nickname):
                raise ValueError("Expected a valid Guest nickname.")
            nickname_key = canonical_name(nickname)
            if nickname_key in self._active_nicknames:
                raise CommandRejected(ErrorCode.NICKNAME_EXISTS)

        if player_id is not None and player_id in self._active_players:
            raise CommandRejected(ErrorCode.ALREADY_LOGGED_IN)

        session_id = uuid4().hex
        if session_id in self._by_session:
            raise RuntimeError("Generated session ID is already active.")
        snapshot = replace(
            entry.authorization,
            connection_state=ConnectionState.AUTHENTICATED,
            session_id=session_id,
            role=role,
            activity=ActivityState.ADMIN_DASHBOARD if role is Role.ADMIN else ActivityState.LOBBY,
        )
        self._connections[connection_id] = _ConnectionEntry(
            snapshot, player_id, nickname_key, nickname if role is Role.GUEST else display_name,
        )
        self._by_session[session_id] = connection_id
        if player_id is not None:
            self._active_players.add(player_id)
        if nickname_key is not None:
            self._active_nicknames.add(nickname_key)
        return snapshot

    def _release_session(self, entry: _ConnectionEntry) -> None:
        session_id = entry.authorization.session_id
        if session_id is not None:
            del self._by_session[session_id]
        if entry.player_id is not None:
            self._active_players.remove(entry.player_id)
        if entry.nickname_key is not None:
            self._active_nicknames.remove(entry.nickname_key)

    def logout(self, connection_id: str) -> AuthorizationSnapshot:
        """Release the active session and keep the negotiated connection."""
        self._assert_owner()
        entry = self._require(connection_id, ConnectionState.AUTHENTICATED)
        snapshot = AuthorizationSnapshot(
            connection_id, ConnectionState.CONNECTED,
            pending_ping_id=entry.authorization.pending_ping_id,
        )
        self._release_session(entry)
        self._connections[connection_id] = _ConnectionEntry(snapshot)
        return snapshot

    def disconnected(self, connection_id: str) -> AuthorizationSnapshot | None:
        """Remove a connection once and return its last snapshot for cleanup."""
        self._assert_owner()
        entry = self._connections.pop(connection_id, None)
        if entry is None:
            return None
        self._release_session(entry)
        return entry.authorization
