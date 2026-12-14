"""Compose the TCP/UDP services and the application lifecycle."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from threading import Event, Thread
from uuid import uuid4

from common.commands import ClientCommand, ServerMessage
from common.constants import (
    COUNTDOWN_SECONDS, HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_TIMEOUT_SECONDS,
    MIN_ROOM_PLAYERS, PROTOCOL_VERSION, RACE_TIMEOUT_SECONDS, READY_TIMEOUT_SECONDS,
)
from common.enums import (
    ActivityState, ConnectionState, Difficulty, PersistenceState, RaceState, Role, RoomState,
    RoomType,
)
from common.error_codes import ErrorCode
from common.models import RoomMember
from common.validators import DEFAULT_PAGE_SIZE, USERNAME, canonical_name
from server.application.authorization import AuthorizationService, AuthorizationSnapshot
from server.application.command_dispatcher import (
    CommandContext, CommandDispatcher, CommandOutcome, CommandRejected, DispatchContractError,
    DispatchResult, DispatchStatus,
)
from server.application.coordinator import ApplicationCoordinator
from server.application.event_admission import EventAdmission
from server.application.event_publisher import Audience, EventPublisher
from server.application.events import ApplicationEvent, EventDraft, EventType, TimerPayload
from server.application.lifecycle import ApplicationLifecycle, POLL_INTERVAL
from server.application.network_adapter import NetworkAdapter
from server.application.scheduler import Scheduler
from server.application.session_registry import SessionRegistry
from server.application.worker_pool import (
    BackgroundWorkerPool, JobDraft, JobSubmitStatus, WorkerJob, WorkerJobRejected,
)
from server.business.auth.passwords import PASSWORD_ITERATIONS, derive_password, verify_password
from server.business.lobby.lobby_service import LobbyService
from server.business.race.models import RaceSession
from server.business.race.practice_engine import (
    PracticeCountdownTickEffect, PracticeEngine, PracticeGhost, PracticeSession, PracticeStartedEffect,
)
from server.business.race.progress_service import RACE_BATCH_INTERVAL_NS, ProgressService
from server.business.race.race_engine import (
    CountdownTickEffect, FinishEffect, RaceCancelledEffect, RaceEngine, RaceFinishedEffect,
    RaceStartedEffect,
)
from server.business.race.text_provider import TextProvider
from server.business.room.room_registry import RoomRegistry
from server.business.room.room_service import RoomService
from server.config import ServerConfig
from server.network.udp_discovery import UDPDiscoveryServer
from server.persistence.db_writer import DbWriter
from server.persistence.jobs import PlayerResultRecord, PracticePersistenceJob, RacePersistenceJob
from server.repositories.account_repository import (
    AccountConstraintViolation, AccountRepository, AccountStoreUnavailable,
)
from server.repositories.race_repository import (
    ChecksumMismatchError, FileStorageError, InvalidTextLengthError, RaceConstraintViolation,
    RaceRepository, RaceStoreUnavailable, TextVersionConflictError, vietnam_week_bounds,
)
from server.repositories.sqlite_repository import SqliteAccountRepository, SqliteRaceRepository

LOGGER = logging.getLogger(__name__)

_ROOM_CHANGING_COMMANDS = frozenset({
    ClientCommand.READY, ClientCommand.UNREADY, ClientCommand.SET_DIFFICULTY,
})
STARTUP_TIMEOUT_SECONDS = 5.0
DIAGNOSTIC_MODE = "NETWORK_SMOKE_TEST"
NANOSECONDS_PER_SECOND = 1_000_000_000
HEARTBEAT_TICK_NS = 100_000_000
COUNTDOWN_TICK_NS = 1_000_000_000
HEARTBEAT_TIMER = "HEARTBEAT"
ROOM_WAIT_TIMER = "ROOM_WAIT"
RACE_COUNTDOWN_TIMER = "RACE_COUNTDOWN"
RACE_TIMEOUT_TIMER = "RACE_TIMEOUT"
RACE_BATCH_TIMER = "RACE_BATCH"
PRACTICE_COUNTDOWN_TIMER = "PRACTICE_COUNTDOWN"
PRACTICE_TIMEOUT_TIMER = "PRACTICE_TIMEOUT"


def hello_data() -> dict[str, str]:
    return {"version": PROTOCOL_VERSION, "mode": DIAGNOSTIC_MODE}


def diagnostic_rejection(command: ClientCommand, version: object) -> str | None:
    if command is not ClientCommand.HELLO:
        return "Business services not available"
    if version != PROTOCOL_VERSION:
        return "Protocol version mismatch"
    return None


@dataclass(frozen=True, slots=True)
class _PendingAccountRequest:
    job_id: str
    command: ClientCommand
    request_id: str
    name: str
    session_id: str | None = None


@dataclass(slots=True)
class _Heartbeat:
    next_ping_ns: int
    expires_at_ns: int


@dataclass(frozen=True, slots=True)
class _SoloGhostRecord:
    correct_chars: int
    duration_ns: int
    duration_ms: int
    wpm: float
    accuracy: float

    def is_better_than(self, other: "_SoloGhostRecord | None") -> bool:
        if other is None:
            return True
        lhs = self.correct_chars * other.duration_ns
        rhs = other.correct_chars * self.duration_ns
        return lhs > rhs or (lhs == rhs and self.duration_ns < other.duration_ns)

    def to_ghost(self, owner_name: str) -> PracticeGhost:
        return PracticeGhost(
            name=f"Bóng ma ({owner_name})",
            wpm=self.wpm,
            accuracy=self.accuracy,
            correct_chars=self.correct_chars,
            duration_ms=self.duration_ms,
        )


class ServerRuntime:
    """Run the VTRP diagnostic or account application on the coordinator."""

    def __init__(
        self,
        config: ServerConfig,
        *,
        clock_ns: Callable[[], int] = time.monotonic_ns,
        text_provider: TextProvider | None = None,
        wait_timeout_seconds: float = READY_TIMEOUT_SECONDS,
        countdown_seconds: int = COUNTDOWN_SECONDS,
        race_timeout_seconds: float = RACE_TIMEOUT_SECONDS,
        progress_interval_ns: int = RACE_BATCH_INTERVAL_NS,
        race_repository: RaceRepository | None = None,
    ) -> None:
        self._config = config
        self._clock_ns = clock_ns
        self._admission = EventAdmission(clock_ns=clock_ns)
        self._scheduler = Scheduler(self._admission, clock_ns=clock_ns)
        self.network = NetworkAdapter(config, self._admission)
        self._discovery: UDPDiscoveryServer | None = None
        self._threads: list[Thread] = []
        self._producer_failed = Event()
        self._shutdown_requested = Event()
        self.ready = Event()
        if config.postgres_accounts:
            self._accounts = AccountRepository()
        elif config.sqlite_path is not None:
            self._accounts = SqliteAccountRepository(db_path=config.sqlite_path)
        else:
            self._accounts = None
        self._custom_text_provider = text_provider is not None
        if race_repository is not None:
            self._race_repo = race_repository
        elif config.postgres_accounts:
            self._race_repo = RaceRepository()
        elif config.sqlite_path is not None:
            self._race_repo = SqliteRaceRepository(db_path=config.sqlite_path)
        else:
            self._race_repo = None
        self._db_writer = (
            DbWriter(self._admission, self._save_persistence_job)
            if self._race_repo is not None else None
        )
        self._pending_persistence: dict[str, RacePersistenceJob | PracticePersistenceJob] = {}
        self._pending_accounts: dict[str, _PendingAccountRequest] = {}
        self._reserved_names: set[str] = set()
        self._heartbeats: dict[str, _Heartbeat] = {}
        self._ping_interval_ns = int(HEARTBEAT_INTERVAL_SECONDS * NANOSECONDS_PER_SECOND)
        self._pong_timeout_ns = int(HEARTBEAT_TIMEOUT_SECONDS * NANOSECONDS_PER_SECOND)
        self._heartbeat_tick_pending = Event()
        self._next_heartbeat_tick_ns = 0
        self._progress_interval_ns = progress_interval_ns
        self._pending_started_race: RaceSession | None = None
        self._pending_started_practice: PracticeSession | None = None
        self._solo_ghost_cache: dict[tuple[str, str], _SoloGhostRecord] = {}
        self._pending_finish_effect: FinishEffect | None = None
        self._pending_chat_room: tuple[str, dict[str, object]] | None = None
        self._pending_chat_private: tuple[str, dict[str, object]] | None = None
        self._pending_chat_global: dict[str, object] | None = None
        self._online_exclude_conn: str | None = None

        handlers = {
            EventType.CONNECTED: self._on_connected,
            EventType.DISCONNECT: self._on_disconnect,
            EventType.COMMAND: self._on_command,
            EventType.PROTOCOL_VIOLATION: self._on_violation,
            EventType.SHUTDOWN: self._on_shutdown,
            EventType.TIMER: self._on_timer,
            EventType.WORKER_COMPLETED: self._on_account_completed,
            EventType.PERSISTENCE_COMPLETED: self._on_persistence_completed,
        }
        self._coordinator = ApplicationCoordinator(self._admission, handlers)
        self._sessions = SessionRegistry(assert_owner=self._coordinator.assert_owner_thread)
        self._rooms = RoomRegistry(assert_owner=self._coordinator.assert_owner_thread)
        self._lobby = LobbyService(self._rooms)
        self._room_service = RoomService(self._rooms, wait_timeout_seconds=wait_timeout_seconds)
        self._texts = text_provider if text_provider is not None else TextProvider()
        self._progress_service = ProgressService()
        self._race_engine = RaceEngine(
            countdown_seconds=countdown_seconds,
            race_timeout_seconds=race_timeout_seconds,
            assert_owner=self._coordinator.assert_owner_thread,
        )
        self._practice_engine = PracticeEngine(
            countdown_seconds=countdown_seconds,
            timeout_seconds=race_timeout_seconds,
            assert_owner=self._coordinator.assert_owner_thread,
        )
        self._account_worker = None
        if self._accounts is not None or self._race_repo is not None:
            worker_handlers = {}
            if self._accounts is not None:
                worker_handlers.update({
                    ClientCommand.REGISTER.value: self._store_player,
                    ClientCommand.GUEST.value: self._check_nickname,
                    ClientCommand.LOGIN.value: self._verify_login,
                    ClientCommand.GET_PROFILE.value: self._query_profile,
                    ClientCommand.UPDATE_PROFILE.value: self._run_update_profile,
                    ClientCommand.CHANGE_PASSWORD.value: self._run_change_password,
                    ClientCommand.LIST_ACCOUNTS.value: self._query_list_accounts,
                    ClientCommand.SET_ACCOUNT_STATUS.value: self._run_set_account_status,
                    ClientCommand.GET_STATS.value: self._query_stats,
                })
            if self._race_repo is not None:
                worker_handlers.update({
                    ClientCommand.GET_LEADERBOARD.value: self._query_leaderboard,
                    ClientCommand.GET_RECORDS.value: self._query_records,
                    ClientCommand.GET_HISTORY.value: self._query_history,
                    ClientCommand.GET_RACE_DETAIL.value: self._query_race_detail,
                    ClientCommand.GET_PRACTICE_HISTORY.value: self._query_practice_history,
                    ClientCommand.GET_PERFORMANCE.value: self._query_performance,
                    ClientCommand.PRACTICE_START.value: self._query_practice_ghosts,
                    ClientCommand.LIST_TEXTS.value: self._query_list_texts,
                    ClientCommand.GET_TEXT.value: self._query_get_text,
                    ClientCommand.ADD_TEXT.value: self._run_add_text,
                    ClientCommand.UPDATE_TEXT.value: self._run_update_text,
                    ClientCommand.SET_TEXT_STATUS.value: self._run_set_text_status,
                })
            self._account_worker = BackgroundWorkerPool(
                self._admission,
                worker_handlers,
                assert_owner=self._coordinator.assert_owner_thread,
                worker_count=1,
            )
        self.lifecycle = ApplicationLifecycle(
            self._admission, self._coordinator, self._account_worker,
            start_producers=self._start_producers,
            stop_ingress=self._stop_ingress,
            quiesce_producers=self._quiesce_producers,
            disconnect=self.network.disconnect,
            disconnect_capacity=config.max_clients,
        )
        self._publisher = EventPublisher(
            self.network.server.manager,
            resolve_audience=self._resolve_audience,
            request_disconnect=self.lifecycle.request_disconnect,
            assert_owner=self._coordinator.assert_owner_thread,
        )
        if config.sessions_enabled:
            authorization = AuthorizationService(
                self._authorization_for,
                lookup_session=self._sessions.lookup_session,
                assert_owner=self._coordinator.assert_owner_thread,
            )
            routes = {
                ClientCommand.HELLO: self._hello,
                ClientCommand.GUEST: self._guest,
                ClientCommand.LOGOUT: self._logout,
                ClientCommand.QUIT: self._quit,
                ClientCommand.PONG: self._pong,
                ClientCommand.LIST_ROOMS: self._list_rooms,
                ClientCommand.CREATE: self._create_room,
                ClientCommand.JOIN: self._join_room,
                ClientCommand.GET_ROOM: self._get_room,
                ClientCommand.LEAVE: self._leave_room,
                ClientCommand.READY: self._ready,
                ClientCommand.UNREADY: self._unready,
                ClientCommand.SET_DIFFICULTY: self._set_difficulty,
                ClientCommand.REPLAY: self._replay,
                ClientCommand.PROGRESS: self._progress,
                ClientCommand.FINISH: self._finish,
                ClientCommand.GET_RESULT: self._get_result,
                ClientCommand.GET_LEADERBOARD: self._get_leaderboard,
                ClientCommand.GET_RECORDS: self._get_records,
                ClientCommand.GET_HISTORY: self._get_history,
                ClientCommand.GET_RACE_DETAIL: self._get_race_detail,
                ClientCommand.GET_PROFILE: self._get_profile,
                ClientCommand.UPDATE_PROFILE: self._update_profile,
                ClientCommand.CHANGE_PASSWORD: self._change_password,
                ClientCommand.LIST_ONLINE: self._list_online,
                ClientCommand.CHAT_ROOM: self._chat_room,
                ClientCommand.CHAT_PRIVATE: self._chat_private,
                ClientCommand.CHAT_GLOBAL: self._chat_global,
                ClientCommand.PRACTICE_START: self._practice_start,
                ClientCommand.PRACTICE_FINISH: self._practice_finish,
                ClientCommand.PRACTICE_CANCEL: self._practice_cancel,
                ClientCommand.GET_PRACTICE_HISTORY: self._get_practice_history,
                ClientCommand.GET_PERFORMANCE: self._get_performance,
                ClientCommand.LIST_TEXTS: self._list_texts,
                ClientCommand.GET_TEXT: self._get_text,
                ClientCommand.ADD_TEXT: self._add_text,
                ClientCommand.UPDATE_TEXT: self._update_text,
                ClientCommand.SET_TEXT_STATUS: self._set_text_status,
                ClientCommand.GET_STATS: self._get_stats,
                ClientCommand.LIST_ACCOUNTS: self._list_accounts,
                ClientCommand.SET_ACCOUNT_STATUS: self._set_account_status,
            }
            if self._accounts is not None:
                routes[ClientCommand.REGISTER] = self._register
                routes[ClientCommand.LOGIN] = self._login
            authorize = authorization.authorize
        else:
            routes = {ClientCommand.HELLO: lambda _: CommandOutcome.ok(hello_data())}

            def authorize(context: CommandContext) -> None:
                # _on_command admits only the version-checked diagnostic HELLO.
                if context.command is not ClientCommand.HELLO:
                    raise CommandRejected(ErrorCode.FEATURE_DISABLED)

        self._dispatcher = CommandDispatcher(
            routes,
            authorize=authorize,
            assert_owner=self._coordinator.assert_owner_thread,
            on_result=self._publish_command_result,
        )

    def _authorization_for(self, connection_id: str) -> AuthorizationSnapshot | None:
        identity = self._sessions.lookup_connection(connection_id)
        if identity is None:
            return None
        room = self._room_service.room_for(identity.session_id)
        if room is None:
            practice = self._practice_engine.active_for_session(identity.session_id)
            if practice is not None:
                return replace(
                    identity,
                    activity=ActivityState.IN_PRACTICE,
                    practice_id=practice.practice_id,
                    practice_state=practice.state,
                )
            return identity
        participant = self._race_engine.participant_for(room.room_id, identity.session_id)
        race = self._race_engine.race_for_room(room.room_id) if participant is not None else None
        return replace(
            identity,
            activity=ActivityState.IN_ROOM,
            room_id=room.room_id,
            room_state=room.state,
            is_host=room.host_id == identity.session_id,
            race_id=race.race_id if race is not None else None,
            participant_state=participant.state if participant is not None else None,
        )

    def _resolve_audience(
        self, audience: Audience, resource_id: str | None, _message: ServerMessage,
    ) -> tuple[str, ...]:
        if audience is Audience.PARTICIPANTS:
            return tuple(
                cid
                for cid, _sid, _name, _role in self._sessions.active_participants()
                if cid != self._online_exclude_conn
            )
        if resource_id is None:
            return ()
        if audience is Audience.ROOM:
            room = self._rooms.get(resource_id)
            if room is None:
                return ()
            session_ids = tuple(member.id for member in room.snapshot.members)
        elif audience is Audience.RACE:
            session_ids = self._race_engine.audience_ids(resource_id)
        else:
            return ()
        return tuple(
            identity.connection_id
            for session_id in session_ids
            if (identity := self._sessions.lookup_session(session_id)) is not None
        )

    def _publish_command_result(self, result: DispatchResult) -> None:
        self._publisher.handle_result(result)
        if result.outcome.status is not DispatchStatus.OK:
            return
        command = result.context.command
        if command in (ClientCommand.JOIN, ClientCommand.REPLAY):
            snapshot = result.outcome.copy_data()
            self._publisher.publish_room(snapshot["room_id"], ServerMessage.ROOM_UPDATE, snapshot)
        elif command in _ROOM_CHANGING_COMMANDS:
            if self._pending_started_race is not None:
                race = self._pending_started_race
                self._pending_started_race = None
                self._broadcast_countdown_started(race, now_ns=result.context.received_at_ns)
                return
            # These replies are small (ready flag / room snapshot); the whole room gets the new snapshot.
            room = self._room_service.room_for(self._room_member(result.context.connection_id).id)
            if room is not None:
                snapshot = self._room_service.snapshot_at(room.room_id, result.context.received_at_ns) or room
                self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, snapshot.to_payload())
        elif command is ClientCommand.PRACTICE_START and self._pending_started_practice is not None:
            practice = self._pending_started_practice
            self._pending_started_practice = None
            self._publish_practice_started(practice, now_ns=result.context.received_at_ns)
        elif command is ClientCommand.FINISH and self._pending_finish_effect is not None:
            effect = self._pending_finish_effect
            self._pending_finish_effect = None
            if effect.race_finished is not None:
                self._finalize_finished_race(effect.race_finished)
            else:
                race = self._race_engine.race_by_id(effect.race_id)
                if race is not None and race.state is RaceState.RACING:
                    self._publisher.publish_race(
                        race.race_id,
                        ServerMessage.RACE,
                        self._progress_service.build_snapshot(race).to_payload(),
                    )
        elif command is ClientCommand.CHAT_ROOM and self._pending_chat_room is not None:
            room_id, payload = self._pending_chat_room
            self._pending_chat_room = None
            self._publisher.publish_room(room_id, ServerMessage.CHAT_MESSAGE, payload)
        elif command is ClientCommand.CHAT_PRIVATE and self._pending_chat_private is not None:
            target_conn, payload = self._pending_chat_private
            self._pending_chat_private = None
            self._publisher.publish_unicast(target_conn, ServerMessage.PRIVATE_MESSAGE, payload)
        elif command is ClientCommand.CHAT_GLOBAL and self._pending_chat_global is not None:
            payload = self._pending_chat_global
            self._pending_chat_global = None
            self._publisher.publish_global(ServerMessage.GLOBAL_MESSAGE, payload)

        if command in (
            ClientCommand.GUEST,
            ClientCommand.LOGOUT,
            ClientCommand.CREATE,
            ClientCommand.JOIN,
            ClientCommand.LEAVE,
            ClientCommand.PRACTICE_START,
            ClientCommand.PRACTICE_FINISH,
            ClientCommand.PRACTICE_CANCEL,
        ):
            self._publish_online_update(exclude_connection_id=result.context.connection_id)

    def _hello(self, context: CommandContext) -> CommandOutcome:
        if context.payload.body["version"] != PROTOCOL_VERSION:
            raise CommandRejected(ErrorCode.VERSION_MISMATCH)
        connection_id = context.connection_id
        self._sessions.complete_hello(connection_id)
        now_ns = self._clock_ns()
        self._heartbeats[connection_id] = _Heartbeat(
            next_ping_ns=now_ns + self._ping_interval_ns,
            expires_at_ns=now_ns + self._pong_timeout_ns,
        )
        return CommandOutcome.ok({
            "version": PROTOCOL_VERSION,
            "server_name": self._config.server_name,
        })

    def _guest(self, context: CommandContext) -> CommandOutcome:
        nickname = context.payload.body["nickname"]
        if self._accounts is None:
            return self._open_guest(context.connection_id, nickname)
        return self._submit_account_job(context, nickname, reserve_error=ErrorCode.NICKNAME_EXISTS)

    def _open_guest(self, connection_id: str, nickname: str) -> CommandOutcome:
        session = self._sessions.open_session(
            connection_id, role=Role.GUEST, nickname=nickname,
        )
        return CommandOutcome.ok({
            "session_id": session.session_id,
            "display_name": nickname,
            "role": Role.GUEST.value,
        })

    def _list_online(self, _context: CommandContext) -> CommandOutcome:
        return CommandOutcome.ok(self._online_payload())

    def _chat_room(self, context: CommandContext) -> CommandOutcome:
        member = self._room_member(context.connection_id)
        room = self._room_service.room_for(member.id)
        if room is None or room.room_id != context.payload.body["room_id"]:
            raise CommandRejected(ErrorCode.NOT_IN_ROOM)
        content = str(context.payload.body["content"]).strip()
        if not content:
            raise CommandRejected(ErrorCode.EMPTY_MESSAGE)
        sent_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        self._pending_chat_room = (
            room.room_id,
            {
                "room_id": room.room_id,
                "sender_id": member.id,
                "sender_name": member.name,
                "content": content,
                "sent_at": sent_at,
            },
        )
        return CommandOutcome.ok({
            "room_id": room.room_id,
            "sent_at": sent_at,
        })

    def _chat_private(self, context: CommandContext) -> CommandOutcome:
        sender = self._sessions.lookup_connection(context.connection_id)
        sender_name = self._sessions.display_name(context.connection_id)
        if sender is None or sender.session_id is None or sender_name is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        recipient_id = str(context.payload.body["recipient_id"])
        if recipient_id == sender.session_id:
            raise CommandRejected(ErrorCode.INVALID_ARGUMENT)
        target = self._sessions.find_participant_session(recipient_id)
        if target is None:
            raise CommandRejected(ErrorCode.RECIPIENT_OFFLINE)
        target_conn_id, recipient_name, _role = target
        content = str(context.payload.body["content"]).strip()
        if not content:
            raise CommandRejected(ErrorCode.EMPTY_MESSAGE)
        sent_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        self._pending_chat_private = (
            target_conn_id,
            {
                "sender_id": sender.session_id,
                "sender_name": sender_name,
                "recipient_id": recipient_id,
                "content": content,
                "sent_at": sent_at,
            },
        )
        return CommandOutcome.ok({
            "recipient_id": recipient_id,
            "recipient_name": recipient_name,
            "content": content,
            "sent_at": sent_at,
        })

    def _chat_global(self, context: CommandContext) -> CommandOutcome:
        sender = self._sessions.lookup_connection(context.connection_id)
        sender_name = self._sessions.display_name(context.connection_id)
        if sender is None or sender.session_id is None or sender_name is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        content = str(context.payload.body["content"]).strip()
        if not content:
            raise CommandRejected(ErrorCode.EMPTY_MESSAGE)
        sent_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        payload: dict[str, object] = {
            "sender_id": sender.session_id,
            "sender_name": sender_name,
            "content": content,
            "sent_at": sent_at,
        }
        self._pending_chat_global = payload
        return CommandOutcome.ok(dict(payload))

    def _online_payload(self) -> dict[str, object]:
        users = []
        for connection_id, session_id, display_name, role in self._sessions.active_participants():
            auth = self._authorization_for(connection_id)
            activity = auth.activity if auth is not None and auth.activity is not None else ActivityState.LOBBY
            users.append({
                "id": session_id,
                "name": display_name,
                "role": role.value,
                "activity": activity.value,
            })
        return {"users": users}

    def _publish_online_update(self, *, exclude_connection_id: str | None = None) -> None:
        self._online_exclude_conn = exclude_connection_id
        try:
            self._publisher.publish_global(ServerMessage.ONLINE_UPDATE, self._online_payload())
        finally:
            self._online_exclude_conn = None

    def _list_rooms(self, context: CommandContext) -> CommandOutcome:
        body = context.payload.body
        difficulty = body.get("difficulty")
        return CommandOutcome.ok(self._lobby.list_rooms(
            page=body["page"],
            page_size=body.get("page_size", DEFAULT_PAGE_SIZE),
            search=body.get("search", ""),
            difficulty=Difficulty(difficulty) if difficulty is not None else None,
        ))

    def _room_member(self, connection_id: str) -> RoomMember:
        identity = self._sessions.lookup_connection(connection_id)
        name = self._sessions.display_name(connection_id)
        if identity is None or identity.session_id is None or name is None:
            raise DispatchContractError("Room command requires an authenticated room identity.")
        return RoomMember(identity.session_id, name, False)

    def _create_room(self, context: CommandContext) -> CommandOutcome:
        body = context.payload.body
        snapshot = self._room_service.create(
            self._room_member(context.connection_id), name=body["room_name"],
            capacity=body["capacity"], room_type=RoomType(body["room_type"]),
            difficulty=Difficulty(body["difficulty"]), password=body.get("password"),
        )
        return CommandOutcome.ok(snapshot.to_payload())

    def _join_room(self, context: CommandContext) -> CommandOutcome:
        body = context.payload.body
        room_id = body["room_id"]
        had_wait_timer = self._room_service.wait_deadline_ns(room_id) is not None
        snapshot = self._room_service.join(
            self._room_member(context.connection_id),
            room_id,
            body.get("password"),
            now_ns=context.received_at_ns,
        )
        if not had_wait_timer and self._room_service.wait_deadline_ns(room_id) is not None:
            self._schedule_room_wait(room_id, context.received_at_ns)
        return CommandOutcome.ok(snapshot.to_payload())

    def _get_room(self, context: CommandContext) -> CommandOutcome:
        member = self._room_member(context.connection_id)
        room = self._room_service.room_for(member.id)
        snapshot = self._room_service.snapshot_at(room.room_id, context.received_at_ns) or room
        return CommandOutcome.ok(snapshot.to_payload())

    def _leave_room(self, context: CommandContext) -> CommandOutcome:
        self._remove_room_membership(
            self._room_member(context.connection_id).id,
            reason="LEFT_ROOM",
            now_ns=context.received_at_ns,
        )
        return CommandOutcome.ok({})

    def _ready(self, context: CommandContext) -> CommandOutcome:
        member_id = self._room_member(context.connection_id).id
        updated = self._room_service.set_ready(member_id, True)
        if self._room_service.should_auto_start(updated.room_id):
            text = self._texts.select_random(updated.difficulty)
            if text is None:
                self._room_service.set_ready(member_id, False)
                raise CommandRejected(ErrorCode.NO_AVAILABLE_TEXT)
            self._scheduler.cancel(timer_kind=ROOM_WAIT_TIMER, target_id=updated.room_id)
            race = self._race_engine.start_countdown(
                updated, text, identities=self._room_identities(updated),
            )
            self._room_service.begin_countdown(updated.room_id)
            self._pending_started_race = race
        return CommandOutcome.ok({"ready": True})

    def _unready(self, context: CommandContext) -> CommandOutcome:
        self._room_service.set_ready(self._room_member(context.connection_id).id, False)
        return CommandOutcome.ok({"ready": False})

    def _set_difficulty(self, context: CommandContext) -> CommandOutcome:
        snapshot = self._room_service.set_difficulty(
            self._room_member(context.connection_id).id,
            Difficulty(context.payload.body["difficulty"]),
        )
        current = self._room_service.snapshot_at(snapshot.room_id, context.received_at_ns) or snapshot
        return CommandOutcome.ok(current.to_payload())

    def _replay(self, context: CommandContext) -> CommandOutcome:
        member_id = self._room_member(context.connection_id).id
        snapshot = self._room_service.replay(member_id, now_ns=context.received_at_ns)
        self._race_engine.clear_room(snapshot.room_id)
        if self._room_service.wait_deadline_ns(snapshot.room_id) is not None:
            self._schedule_room_wait(snapshot.room_id, context.received_at_ns)
        return CommandOutcome.ok(snapshot.to_payload())

    def _progress(self, context: CommandContext) -> CommandOutcome:
        member_id = self._room_member(context.connection_id).id
        body = context.payload.body
        race = self._race_engine.race_by_id(body["race_id"])
        self._progress_service.record_progress(
            race,
            member_id,
            body["correct_chars"],
            now_ns=context.received_at_ns,
        )
        return CommandOutcome.no_reply()

    def _finish(self, context: CommandContext) -> CommandOutcome:
        member_id = self._room_member(context.connection_id).id
        body = context.payload.body
        effect = self._race_engine.submit_finish(
            body["race_id"],
            member_id,
            body["content"],
            received_at_ns=context.received_at_ns,
        )
        self._pending_finish_effect = effect
        item = effect.result_item
        return CommandOutcome.ok({
            "race_id": effect.race_id,
            "status": item.status.value,
            "rank": item.rank,
            "wpm": item.wpm,
            "accuracy": item.accuracy,
            "duration_ms": item.duration_ms,
            "mistakes": [
                {"char": ch, "count": count}
                for ch, count in effect.mistakes
            ],
        })

    def _get_result(self, context: CommandContext) -> CommandOutcome:
        member_id = self._room_member(context.connection_id).id
        snapshot = self._race_engine.get_result(context.payload.body["race_id"], member_id)
        return CommandOutcome.ok(snapshot.to_payload())

    def _get_leaderboard(self, context: CommandContext) -> CommandOutcome:
        body = context.payload.body
        week_start = body["week_start"]
        page = body["page"]
        page_size = body.get("page_size", DEFAULT_PAGE_SIZE)
        if self._race_repo is None:
            _, _, week_end = vietnam_week_bounds(week_start)
            return CommandOutcome.ok({
                "week_start": week_start,
                "week_end_exclusive": week_end,
                "page": page,
                "page_size": page_size,
                "total": 0,
                "entries": [],
            })
        return self._submit_query_job(
            context,
            {"week_start": week_start, "page": page, "page_size": page_size},
        )

    def _get_records(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        difficulty = context.payload.body.get("difficulty")
        return self._submit_query_job(
            context,
            {"account_id": account_id, "difficulty": difficulty},
        )

    def _get_history(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "account_id": account_id,
                "page": body["page"],
                "page_size": body.get("page_size", DEFAULT_PAGE_SIZE),
                "status": body.get("status"),
            },
        )

    def _get_race_detail(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        return self._submit_query_job(
            context,
            {"account_id": account_id, "race_id": context.payload.body["race_id"]},
        )

    def _get_profile(self, context: CommandContext) -> CommandOutcome:
        if self._accounts is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        return self._submit_query_job(context, {"account_id": account_id})

    def _update_profile(self, context: CommandContext) -> CommandOutcome:
        if self._accounts is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        display_name = str(context.payload.body["display_name"]).strip()
        if not display_name:
            raise CommandRejected(ErrorCode.INVALID_ARGUMENT)
        return self._submit_query_job(
            context,
            {"account_id": account_id, "display_name": display_name},
        )

    def _change_password(self, context: CommandContext) -> CommandOutcome:
        if self._accounts is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "account_id": account_id,
                "current_password": body["current_password"],
                "new_password": body["new_password"],
            },
        )

    def _get_practice_history(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "account_id": account_id,
                "page": body["page"],
                "page_size": body.get("page_size", DEFAULT_PAGE_SIZE),
            },
        )

    def _get_performance(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_player_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "account_id": account_id,
                "from_date": body["from_date"],
                "to_date": body["to_date"],
            },
        )

    def _require_admin_account_id(self, connection_id: str) -> int:
        identity = self._sessions.lookup_connection(connection_id)
        if identity is None or identity.session_id is None or identity.role is not Role.ADMIN:
            raise CommandRejected(ErrorCode.FORBIDDEN)
        account_id = self._sessions.account_id_for_session(identity.session_id)
        if account_id is None:
            raise CommandRejected(ErrorCode.FORBIDDEN)
        return account_id

    def _list_texts(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "page": body["page"],
                "page_size": body.get("page_size", DEFAULT_PAGE_SIZE),
                "difficulty": body.get("difficulty"),
                "status": body.get("status"),
            },
        )

    def _get_text(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {"text_id": body["text_id"], "version": body["version"]},
        )

    def _add_text(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "title": body["title"],
                "content": body["content"],
                "difficulty": body["difficulty"],
                "created_by": account_id,
            },
        )

    def _update_text(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        account_id = self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {
                "text_id": body["text_id"],
                "expected_version": body["expected_version"],
                "title": body["title"],
                "content": body["content"],
                "difficulty": body["difficulty"],
                "created_by": account_id,
            },
        )

    def _set_text_status(self, context: CommandContext) -> CommandOutcome:
        if self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {"text_id": body["text_id"], "status": body["status"]},
        )

    def _list_accounts(self, context: CommandContext) -> CommandOutcome:
        if self._accounts is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        return self._submit_query_job(
            context,
            {"page": body["page"], "page_size": body.get("page_size", DEFAULT_PAGE_SIZE)},
        )

    def _set_account_status(self, context: CommandContext) -> CommandOutcome:
        if self._accounts is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        actor_id = self._require_admin_account_id(context.connection_id)
        body = context.payload.body
        target_id = body["player_id"]
        if target_id == actor_id:
            raise CommandRejected(ErrorCode.FORBIDDEN)
        return self._submit_query_job(
            context,
            {"player_id": target_id, "status": body["status"]},
        )

    def _get_stats(self, context: CommandContext) -> CommandOutcome:
        self._require_admin_account_id(context.connection_id)
        section = context.payload.body["section"]
        connected_clients, authenticated_sessions = self._sessions.stats_snapshot()
        network_stats = {
            "connected_clients": connected_clients,
            "authenticated_sessions": authenticated_sessions,
            "active_rooms": len(self._rooms.list_rooms()),
            "active_races": self._race_engine.active_count(),
            "active_practices": self._practice_engine.active_count(),
        }
        if section == "NETWORK":
            return CommandOutcome.ok({"section": "NETWORK", "network": network_stats})
        if self._accounts is None or self._race_repo is None:
            raise CommandRejected(ErrorCode.FEATURE_DISABLED)
        return self._submit_query_job(
            context,
            {"section": section, "network": network_stats},
        )

    @staticmethod
    def _ghost_owner_key(role: Role, account_id: int | None, session_id: str) -> str:
        if role is Role.PLAYER and account_id is not None:
            return f"acc:{account_id}"
        return f"guest:{session_id}"

    def _clear_guest_ghosts(self, session_id: str | None) -> None:
        if session_id is None:
            return
        owner_key = f"guest:{session_id}"
        stale = [key for key in self._solo_ghost_cache if key[0] == owner_key]
        for key in stale:
            del self._solo_ghost_cache[key]

    def _merged_ghosts_for_owner(
        self,
        owner_key: str,
        db_ghosts: dict[str, dict[str, object]] | None = None,
    ) -> dict[str, _SoloGhostRecord]:
        merged: dict[str, _SoloGhostRecord] = {}
        if db_ghosts:
            for version_id, raw in db_ghosts.items():
                merged[str(version_id)] = _SoloGhostRecord(
                    correct_chars=int(raw["correct_chars"]),
                    duration_ns=int(raw["duration_ns"]),
                    duration_ms=int(raw["duration_ms"]),
                    wpm=float(raw["wpm"]),
                    accuracy=float(raw["accuracy"]),
                )
        for (cached_owner, version_id), rec in self._solo_ghost_cache.items():
            if cached_owner != owner_key:
                continue
            if rec.is_better_than(merged.get(version_id)):
                merged[version_id] = rec
        return merged

    def _finalize_practice_start(
        self,
        *,
        connection_id: str,
        session_id: str,
        role: Role,
        account_id: int | None,
        difficulty: Difficulty,
        with_ghost: bool,
        db_ghosts: dict[str, dict[str, object]] | None = None,
    ) -> tuple[PracticeSession, dict[str, object]]:
        if self._room_service.room_for(session_id) is not None:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        owner_key = self._ghost_owner_key(role, account_id, session_id)
        ghost_map = self._merged_ghosts_for_owner(owner_key, db_ghosts) if with_ghost else {}
        text = self._texts.select_for_practice(
            difficulty,
            preferred_version_ids=ghost_map.keys() if with_ghost else frozenset(),
        )
        if text is None:
            raise CommandRejected(ErrorCode.NO_AVAILABLE_TEXT)
        ghost_rec = ghost_map.get(text.text_version_id) if with_ghost else None
        display_name = self._sessions.display_name(connection_id) or "Bạn"
        ghost = ghost_rec.to_ghost(display_name) if ghost_rec is not None else None
        practice = self._practice_engine.start(
            session_id=session_id,
            connection_id=connection_id,
            role=role,
            account_id=account_id,
            text=text,
            ghost=ghost,
        )
        return practice, {
            "practice_id": practice.practice_id,
            "difficulty": practice.text.difficulty.value,
            "state": practice.state.value,
        }

    def _practice_start(self, context: CommandContext) -> CommandOutcome:
        identity = self._sessions.lookup_connection(context.connection_id)
        if identity is None or identity.session_id is None or identity.role is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        difficulty = Difficulty(context.payload.body["difficulty"])
        with_ghost = bool(context.payload.body.get("with_ghost", True))
        if self._practice_engine.active_for_session(identity.session_id) is not None:
            raise CommandRejected(ErrorCode.PRACTICE_ALREADY_ACTIVE)
        if self._texts.select_random(difficulty) is None:
            raise CommandRejected(ErrorCode.NO_AVAILABLE_TEXT)
        account_id = self._sessions.account_id_for_session(identity.session_id)
        if (
            with_ghost
            and self._race_repo is not None
            and account_id is not None
            and self._account_worker is not None
            and hasattr(self._race_repo, "get_best_solo_ghosts")
        ):
            return self._submit_query_job(
                context,
                {"account_id": account_id, "difficulty": difficulty.value},
            )
        practice, reply_data = self._finalize_practice_start(
            connection_id=context.connection_id,
            session_id=identity.session_id,
            role=identity.role,
            account_id=account_id,
            difficulty=difficulty,
            with_ghost=with_ghost,
        )
        self._pending_started_practice = practice
        return CommandOutcome.ok(reply_data)

    def _practice_finish(self, context: CommandContext) -> CommandOutcome:
        identity = self._sessions.lookup_connection(context.connection_id)
        if identity is None or identity.session_id is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        body = context.payload.body
        effect = self._practice_engine.finish(
            session_id=identity.session_id,
            practice_id=body["practice_id"],
            typed_content=body["content"],
            received_at_ns=context.received_at_ns,
        )
        self._scheduler.cancel(timer_kind=PRACTICE_TIMEOUT_TIMER, target_id=effect.practice_id)
        if effect.correct_chars * 2 >= effect.total_chars:
            owner_key = self._ghost_owner_key(effect.role, effect.account_id, effect.session_id)
            cache_key = (owner_key, effect.text_version_id)
            candidate = _SoloGhostRecord(
                correct_chars=effect.correct_chars,
                duration_ns=effect.duration_ns,
                duration_ms=effect.duration_ms,
                wpm=effect.wpm,
                accuracy=effect.accuracy,
            )
            if candidate.is_better_than(self._solo_ghost_cache.get(cache_key)):
                self._solo_ghost_cache[cache_key] = candidate
        saved = False
        if self._db_writer is not None and effect.role is Role.PLAYER and effect.account_id is not None:
            job = PracticePersistenceJob(
                job_id=uuid4().hex,
                practice_id=effect.practice_id,
                account_id=effect.account_id,
                text_version_id=effect.text_version_id,
                correct_chars=effect.correct_chars,
                duration_ns=effect.duration_ns,
                started_at=effect.started_at_utc,
                finished_at=effect.finished_at_utc,
                session_id=effect.session_id,
            )
            self._pending_persistence[job.job_id] = job
            if self._db_writer.submit(job):
                saved = True
            else:
                del self._pending_persistence[job.job_id]
        return CommandOutcome.ok({
            "practice_id": effect.practice_id,
            "status": "COMPLETED",
            "wpm": effect.wpm,
            "accuracy": effect.accuracy,
            "correct_chars": effect.correct_chars,
            "total_chars": effect.total_chars,
            "duration_ms": effect.duration_ms,
            "saved": saved,
            "mistakes": [
                {"char": ch, "count": count}
                for ch, count in effect.mistakes
            ],
        })

    def _practice_cancel(self, context: CommandContext) -> CommandOutcome:
        identity = self._sessions.lookup_connection(context.connection_id)
        if identity is None or identity.session_id is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        practice = self._practice_engine.cancel(
            session_id=identity.session_id,
            practice_id=context.payload.body["practice_id"],
        )
        self._scheduler.cancel(timer_kind=PRACTICE_COUNTDOWN_TIMER, target_id=practice.practice_id)
        self._scheduler.cancel(timer_kind=PRACTICE_TIMEOUT_TIMER, target_id=practice.practice_id)
        return CommandOutcome.ok({
            "practice_id": practice.practice_id,
            "status": practice.state.value,
        })

    def _publish_practice_started(self, practice: PracticeSession, *, now_ns: int) -> None:
        payload: dict[str, object] = {
            "practice_id": practice.practice_id,
            "text_version_id": practice.text.text_version_id,
            "title": practice.text.title,
            "difficulty": practice.text.difficulty.value,
            "content": practice.text.content,
            "char_count": practice.text.char_count,
        }
        if practice.ghost is not None:
            payload["ghost"] = practice.ghost.to_payload()
        self._publisher.publish_unicast(
            practice.connection_id,
            ServerMessage.PRACTICE_TEXT,
            payload,
        )
        self._publisher.publish_unicast(
            practice.connection_id,
            ServerMessage.PRACTICE_COUNTDOWN,
            {"practice_id": practice.practice_id, "seconds": practice.countdown_remaining},
        )
        self._scheduler.schedule(
            timer_kind=PRACTICE_COUNTDOWN_TIMER,
            target_id=practice.practice_id,
            generation=practice.generation,
            delay_ns=COUNTDOWN_TICK_NS,
            base_ns=now_ns,
        )

    def _cancel_active_practice(self, session_id: str | None) -> None:
        practice = self._practice_engine.cancel_active(session_id)
        if practice is None:
            return
        self._scheduler.cancel(timer_kind=PRACTICE_COUNTDOWN_TIMER, target_id=practice.practice_id)
        self._scheduler.cancel(timer_kind=PRACTICE_TIMEOUT_TIMER, target_id=practice.practice_id)

    def _require_player_account_id(self, connection_id: str) -> int:
        identity = self._sessions.lookup_connection(connection_id)
        if identity is None or identity.session_id is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        account_id = self._sessions.account_id_for_session(identity.session_id)
        if account_id is None:
            raise CommandRejected(ErrorCode.FORBIDDEN)
        return account_id

    def _submit_query_job(self, context: CommandContext, data: dict[str, object]) -> CommandOutcome:
        connection_id = context.connection_id
        if connection_id in self._pending_accounts or self._account_worker is None:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        identity = self._sessions.lookup_connection(connection_id)
        if identity is None or identity.session_id is None:
            raise CommandRejected(ErrorCode.UNAUTHENTICATED)
        result = self._account_worker.submit(JobDraft(
            operation=context.command.value,
            connection_id=connection_id,
            session_generation=1,
            data=data,
        ))
        if result.status in (JobSubmitStatus.FULL, JobSubmitStatus.CONNECTION_FULL):
            raise CommandRejected(ErrorCode.SERVER_FULL)
        if not result.accepted:
            raise DispatchContractError("Worker rejected a configured query job.")
        self._pending_accounts[connection_id] = _PendingAccountRequest(
            result.job_id, context.command, context.request_id, "", session_id=identity.session_id,
        )
        return CommandOutcome.deferred(result.job_id)

    def _room_identities(self, snapshot) -> dict[str, tuple[Role, int | None]]:
        identities: dict[str, tuple[Role, int | None]] = {}
        for member in snapshot.members:
            auth = self._sessions.lookup_session(member.id)
            role = auth.role if auth is not None and auth.role is not None else Role.GUEST
            identities[member.id] = (role, self._sessions.account_id_for_session(member.id))
        return identities

    def _schedule_room_wait(self, room_id: str, base_ns: int) -> None:
        deadline_ns = self._room_service.wait_deadline_ns(room_id)
        if deadline_ns is None:
            return
        self._scheduler.schedule(
            timer_kind=ROOM_WAIT_TIMER,
            target_id=room_id,
            generation=self._room_service.wait_generation(room_id),
            delay_ns=max(0, deadline_ns - base_ns),
            base_ns=base_ns,
        )

    def _broadcast_countdown_started(self, race: RaceSession, *, now_ns: int) -> None:
        room = self._room_service.snapshot_at(race.room_id, now_ns)
        if room is not None:
            self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, room.to_payload())
        self._publisher.publish_race(
            race.race_id,
            ServerMessage.TEXT,
            {
                "race_id": race.race_id,
                "text_version_id": race.text.text_version_id,
                "content": race.text.content,
                "char_count": race.text.char_count,
            },
        )
        self._publisher.publish_race(
            race.race_id,
            ServerMessage.COUNTDOWN,
            {"race_id": race.race_id, "seconds": race.countdown_remaining},
        )
        self._scheduler.schedule(
            timer_kind=RACE_COUNTDOWN_TIMER,
            target_id=race.race_id,
            generation=race.generation,
            delay_ns=COUNTDOWN_TICK_NS,
            base_ns=now_ns,
        )

    def _remove_room_membership(
        self, session_id: str | None, *, reason: str = "DISCONNECTED", now_ns: int | None = None,
    ) -> None:
        current_room = self._room_service.room_for(session_id)
        if current_room is None or session_id is None:
            return
        room_id = current_room.room_id
        effect = self._race_engine.handle_member_removed(room_id, session_id, reason=reason)
        if isinstance(effect, RaceCancelledEffect):
            self._scheduler.cancel(timer_kind=RACE_COUNTDOWN_TIMER, target_id=effect.race_id)
            self._room_service.cancel_countdown(room_id)
            room = self._room_service.leave(session_id, now_ns=now_ns)
            self._publisher.publish_race(
                effect.race_id,
                ServerMessage.RACE_CANCELLED,
                {"race_id": effect.race_id, "reason": effect.reason},
            )
            if room is not None:
                self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, room.to_payload())
            return
        if isinstance(effect, RaceFinishedEffect):
            room = self._room_service.finish_race(room_id)
            room = self._room_service.leave(session_id, now_ns=now_ns)
            self._finalize_finished_race(effect, publish_room=room is not None)
            if room is None:
                self._race_engine.clear_room(room_id)
            return

        room = self._room_service.leave(session_id, now_ns=now_ns)
        if room is None:
            self._scheduler.cancel(timer_kind=ROOM_WAIT_TIMER, target_id=room_id)
            self._race_engine.clear_room(room_id)
            return
        if room.state is RoomState.WAITING and self._room_service.wait_deadline_ns(room_id) is None:
            self._scheduler.cancel(timer_kind=ROOM_WAIT_TIMER, target_id=room_id)
        self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, room.to_payload())

    def _register(self, context: CommandContext) -> CommandOutcome:
        username = canonical_name(context.payload.body["username"])
        if not USERNAME.check(username):
            raise CommandRejected(ErrorCode.INVALID_ARGUMENT)
        return self._submit_account_job(context, username, reserve_error=ErrorCode.USERNAME_EXISTS)

    def _login(self, context: CommandContext) -> CommandOutcome:
        username = canonical_name(context.payload.body["username"])
        if not USERNAME.check(username):
            raise CommandRejected(ErrorCode.INVALID_ARGUMENT)
        return self._submit_account_job(context, username)

    def _logout(self, context: CommandContext) -> CommandOutcome:
        identity = self._sessions.lookup_connection(context.connection_id)
        self._sessions.logout(context.connection_id)
        self._clear_guest_ghosts(identity.session_id)
        self._cancel_active_practice(identity.session_id)
        self._remove_room_membership(
            identity.session_id, reason="LOGOUT", now_ns=context.received_at_ns,
        )
        return CommandOutcome.ok({})

    def _quit(self, context: CommandContext) -> CommandOutcome:
        self._forget_connection(
            context.connection_id, reason="QUIT", now_ns=context.received_at_ns,
        )
        return CommandOutcome.ok({})

    def _pong(self, context: CommandContext) -> CommandOutcome:
        # Authorization has matched the PONG to the current pending PING.
        heartbeat = self._heartbeats[context.connection_id]
        if context.received_at_ns < heartbeat.expires_at_ns:
            heartbeat.expires_at_ns = context.received_at_ns + self._pong_timeout_ns
            self._sessions.set_pending_ping(context.connection_id, None)
        return CommandOutcome.no_reply()

    def _submit_account_job(
        self, context: CommandContext, name: str, *, reserve_error: ErrorCode | None = None,
    ) -> CommandOutcome:
        connection_id = context.connection_id
        if connection_id in self._pending_accounts:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        key = canonical_name(name)
        if reserve_error is not None and (
            key in self._reserved_names or self._sessions.guest_name_active(key)
        ):
            raise CommandRejected(reserve_error)

        data = {"name": key}
        if context.command in (ClientCommand.REGISTER, ClientCommand.LOGIN):
            data["password"] = context.payload.body["password"]
        if context.command is ClientCommand.REGISTER:
            data["display_name"] = context.payload.body["display_name"]
        result = self._account_worker.submit(JobDraft(
            operation=context.command.value, connection_id=connection_id,
            session_generation=0, data=data,
        ))
        if result.status in (JobSubmitStatus.FULL, JobSubmitStatus.CONNECTION_FULL):
            raise CommandRejected(ErrorCode.SERVER_FULL)
        if not result.accepted:
            raise DispatchContractError("Account worker rejected a configured job.")

        self._pending_accounts[connection_id] = _PendingAccountRequest(
            result.job_id, context.command, context.request_id, name,
        )
        if reserve_error is not None:
            self._reserved_names.add(key)
        return CommandOutcome.deferred(result.job_id)

    def _store_player(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            if self._accounts.username_exists(fields["name"]):
                raise WorkerJobRejected(ErrorCode.USERNAME_EXISTS)
            digest, salt, iterations = derive_password(fields["password"])
            player_id = self._accounts.create_player(
                fields["name"], fields["display_name"], digest, salt, iterations,
            )
        except AccountConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if player_id is None:
            raise WorkerJobRejected(ErrorCode.USERNAME_EXISTS)
        return {"player_id": player_id}

    def _check_nickname(self, job: WorkerJob) -> dict[str, object]:
        try:
            exists = self._accounts.username_exists(job.copy_data()["name"])
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if exists:
            raise WorkerJobRejected(ErrorCode.NICKNAME_EXISTS)
        return {}

    def _verify_login(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            account = self._accounts.find_credentials(fields["name"])
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

        password = fields["password"]
        if account is None:
            # Spend the default KDF work even when there is no stored digest.
            verify_password(password, bytes(32), bytes(16), PASSWORD_ITERATIONS)
            raise WorkerJobRejected(ErrorCode.INVALID_CREDENTIALS)
        if not verify_password(password, account.password_hash, account.password_salt,
                               account.password_iterations):
            raise WorkerJobRejected(ErrorCode.INVALID_CREDENTIALS)
        if account.status == "LOCKED":
            raise WorkerJobRejected(ErrorCode.ACCOUNT_LOCKED)
        if account.status != "ACTIVE" or account.role not in (Role.PLAYER, Role.ADMIN):
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED)
        return {
            "player_id": account.player_id,
            "display_name": account.display_name,
            "role": account.role,
        }

    def _open_account_session(
        self, connection_id: str, identity: dict[str, object],
    ) -> CommandOutcome:
        session = self._sessions.open_session(
            connection_id, role=Role(identity["role"]), player_id=identity["player_id"],
            display_name=identity["display_name"],
        )
        return CommandOutcome.ok({**identity, "session_id": session.session_id})

    def _query_leaderboard(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            return self._race_repo.get_weekly_leaderboard(
                week_start=fields["week_start"],
                page=fields["page"],
                page_size=fields["page_size"],
            )
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_records(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        difficulty = fields["difficulty"]
        try:
            return self._race_repo.get_personal_records(
                account_id=fields["account_id"],
                difficulty=Difficulty(difficulty) if difficulty is not None else None,
            )
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_history(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            return self._race_repo.get_history(
                account_id=fields["account_id"],
                page=fields["page"],
                page_size=fields["page_size"],
                status=fields["status"],
            )
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_race_detail(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            detail = self._race_repo.get_race_detail(
                account_id=fields["account_id"],
                race_id=fields["race_id"],
            )
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if detail is None:
            raise WorkerJobRejected(ErrorCode.RESULT_NOT_FOUND)
        return detail

    def _query_practice_history(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            return self._race_repo.get_practice_history(
                account_id=fields["account_id"],
                page=fields["page"],
                page_size=fields["page_size"],
            )
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_practice_ghosts(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        difficulty = fields["difficulty"]
        try:
            ghosts = self._race_repo.get_best_solo_ghosts(
                account_id=fields["account_id"],
                difficulty=Difficulty(difficulty),
            )
            return {"difficulty": difficulty, "ghosts": ghosts}
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_performance(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            return self._race_repo.get_performance(
                account_id=fields["account_id"],
                from_date=fields["from_date"],
                to_date=fields["to_date"],
            )
        except ValueError:
            raise WorkerJobRejected(ErrorCode.INVALID_DATE_RANGE) from None
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_list_texts(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        diff = fields["difficulty"]
        try:
            return self._race_repo.list_texts(
                page=fields["page"],
                page_size=fields["page_size"],
                difficulty=Difficulty(diff) if diff is not None else None,
                status=fields["status"],
            )
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_get_text(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            text = self._race_repo.get_text(text_id=fields["text_id"], version=fields["version"])
        except ChecksumMismatchError:
            raise WorkerJobRejected(ErrorCode.CHECKSUM_MISMATCH) from None
        except FileStorageError:
            raise WorkerJobRejected(ErrorCode.FILE_STORAGE_ERROR) from None
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if text is None:
            raise WorkerJobRejected(ErrorCode.TEXT_NOT_FOUND)
        return text

    def _reload_passages_payload(self) -> list[dict[str, object]]:
        return [
            {
                "text_version_id": p.text_version_id,
                "difficulty": p.difficulty.value,
                "content": p.content,
                "char_count": p.char_count,
                "title": p.title,
            }
            for p in self._race_repo.load_active_passages()
        ]

    def _run_add_text(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            item = self._race_repo.add_text(
                title=fields["title"],
                content=fields["content"],
                difficulty=Difficulty(fields["difficulty"]),
                created_by=fields["created_by"],
            )
            return {**item, "_reload_passages": self._reload_passages_payload()}
        except InvalidTextLengthError:
            raise WorkerJobRejected(ErrorCode.INVALID_TEXT_LENGTH) from None
        except FileStorageError:
            raise WorkerJobRejected(ErrorCode.FILE_STORAGE_ERROR) from None
        except RaceConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _run_update_text(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            item = self._race_repo.update_text(
                text_id=fields["text_id"],
                expected_version=fields["expected_version"],
                title=fields["title"],
                content=fields["content"],
                difficulty=Difficulty(fields["difficulty"]),
                created_by=fields["created_by"],
            )
            if item is None:
                raise WorkerJobRejected(ErrorCode.TEXT_NOT_FOUND)
            return {**item, "_reload_passages": self._reload_passages_payload()}
        except TextVersionConflictError:
            raise WorkerJobRejected(ErrorCode.TEXT_VERSION_CONFLICT) from None
        except InvalidTextLengthError:
            raise WorkerJobRejected(ErrorCode.INVALID_TEXT_LENGTH) from None
        except FileStorageError:
            raise WorkerJobRejected(ErrorCode.FILE_STORAGE_ERROR) from None
        except RaceConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _run_set_text_status(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            item = self._race_repo.set_text_status(
                text_id=fields["text_id"], status=fields["status"],
            )
            if item is None:
                raise WorkerJobRejected(ErrorCode.TEXT_NOT_FOUND)
            return {**item, "_reload_passages": self._reload_passages_payload()}
        except RaceConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except RaceStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _query_list_accounts(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            return self._accounts.list_accounts(page=fields["page"], page_size=fields["page_size"])
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

    def _run_set_account_status(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            target = self._accounts.find_credentials_by_id(fields["player_id"])
            if target is None:
                raise WorkerJobRejected(ErrorCode.ACCOUNT_NOT_FOUND)
            if target.role == Role.ADMIN.value and fields["status"] == "LOCKED":
                raise WorkerJobRejected(ErrorCode.FORBIDDEN)
            updated = self._accounts.set_account_status(fields["player_id"], fields["status"])
        except AccountConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if updated is None:
            raise WorkerJobRejected(ErrorCode.ACCOUNT_NOT_FOUND)
        return updated

    def _query_stats(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        section = fields["section"]
        try:
            business = {
                **self._accounts.account_stats(),
                **self._race_repo.business_stats(),
            }
        except (AccountStoreUnavailable, RaceStoreUnavailable):
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        reply: dict[str, object] = {"section": section, "business": business}
        if section == "ALL":
            reply["network"] = fields["network"]
        return reply

    def _query_profile(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            profile = self._accounts.find_profile(fields["account_id"])
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if profile is None:
            raise WorkerJobRejected(ErrorCode.ACCOUNT_NOT_FOUND)
        return profile

    def _run_update_profile(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        try:
            profile = self._accounts.update_display_name(fields["account_id"], fields["display_name"])
        except AccountConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if profile is None:
            raise WorkerJobRejected(ErrorCode.ACCOUNT_NOT_FOUND)
        return profile

    def _run_change_password(self, job: WorkerJob) -> dict[str, object]:
        fields = job.copy_data()
        current_password = fields["current_password"]
        new_password = fields["new_password"]
        try:
            account = self._accounts.find_credentials_by_id(fields["account_id"])
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None

        if account is None:
            verify_password(current_password, bytes(32), bytes(16), PASSWORD_ITERATIONS)
            raise WorkerJobRejected(ErrorCode.ACCOUNT_NOT_FOUND)
        if not verify_password(
            current_password, account.password_hash, account.password_salt, account.password_iterations,
        ):
            raise WorkerJobRejected(ErrorCode.INVALID_CREDENTIALS)
        if account.status == "LOCKED":
            raise WorkerJobRejected(ErrorCode.ACCOUNT_LOCKED)
        if new_password == current_password:
            raise WorkerJobRejected(ErrorCode.INVALID_PASSWORD)

        digest, salt, iterations = derive_password(new_password)
        try:
            updated = self._accounts.update_password(fields["account_id"], digest, salt, iterations)
        except AccountConstraintViolation:
            raise WorkerJobRejected(ErrorCode.PERSISTENCE_FAILED) from None
        except AccountStoreUnavailable:
            raise WorkerJobRejected(ErrorCode.DATABASE_UNAVAILABLE) from None
        if not updated:
            raise WorkerJobRejected(ErrorCode.ACCOUNT_NOT_FOUND)
        return {}

    def _on_account_completed(self, event: ApplicationEvent) -> None:
        connection_id = event.connection_id
        completion = event.payload
        pending = self._pending_accounts.get(connection_id)
        expected_gen = 0 if pending is not None and pending.session_id is None else 1
        if (pending is None or pending.job_id != completion.job_id
                or pending.command.value != completion.operation
                or completion.session_generation != expected_gen):
            raise DispatchContractError("Account completion does not match its pending request.")

        del self._pending_accounts[connection_id]
        if pending.command in (ClientCommand.REGISTER, ClientCommand.GUEST):
            self._reserved_names.remove(canonical_name(pending.name))
        snapshot = self._sessions.lookup_connection(connection_id)
        if snapshot is None:
            return

        if pending.session_id is not None:
            if (
                snapshot.connection_state is not ConnectionState.AUTHENTICATED
                or snapshot.session_id != pending.session_id
            ):
                return
            if completion.succeeded and pending.command is ClientCommand.UPDATE_PROFILE:
                self._sessions.update_display_name(
                    connection_id,
                    str(completion.copy_data()["display_name"]),
                )
            reply_data = completion.copy_data() if completion.succeeded else {}
            if completion.succeeded and "_reload_passages" in reply_data:
                raw_passages = reply_data.pop("_reload_passages")
                if not self._custom_text_provider and raw_passages:
                    from server.business.race.models import TextPassage
                    passages = tuple(
                        TextPassage(
                            text_version_id=p["text_version_id"],
                            difficulty=Difficulty(p["difficulty"]),
                            content=p["content"],
                            char_count=p["char_count"],
                            title=p["title"],
                        )
                        for p in raw_passages
                    )
                    self._texts = TextProvider(passages)
            if (
                completion.succeeded
                and pending.command is ClientCommand.SET_ACCOUNT_STATUS
                and reply_data.get("status") == "LOCKED"
            ):
                locked_conn = self._sessions.connection_for_player(int(reply_data["player_id"]))
                if locked_conn is not None and locked_conn != connection_id:
                    self._publisher.publish_unicast(
                        locked_conn,
                        ServerMessage.SESSION_ENDED,
                        {"reason": "ACCOUNT_LOCKED"},
                    )
                    self._close(locked_conn, "Account locked")
            outcome = (
                CommandOutcome.ok(reply_data)
                if completion.succeeded
                else CommandOutcome.err(completion.error_code)
            )
            if pending.command is ClientCommand.PRACTICE_START:
                if completion.succeeded and snapshot.role is not None:
                    try:
                        practice, start_reply = self._finalize_practice_start(
                            connection_id=connection_id,
                            session_id=pending.session_id,
                            role=snapshot.role,
                            account_id=self._sessions.account_id_for_session(pending.session_id),
                            difficulty=Difficulty(str(reply_data["difficulty"])),
                            with_ghost=True,
                            db_ghosts=reply_data.get("ghosts"),
                        )
                    except CommandRejected as error:
                        outcome = CommandOutcome.err(error.code)
                        self._publisher.publish_reply(connection_id, pending.command, pending.request_id, outcome)
                    else:
                        self._publisher.publish_reply(
                            connection_id, pending.command, pending.request_id, CommandOutcome.ok(start_reply),
                        )
                        self._publish_practice_started(practice, now_ns=event.received_at_ns)
                        self._publish_online_update(exclude_connection_id=connection_id)
                else:
                    self._publisher.publish_reply(connection_id, pending.command, pending.request_id, outcome)
                return
            self._publisher.publish_reply(connection_id, pending.command, pending.request_id, outcome)
            if completion.succeeded and pending.command is ClientCommand.UPDATE_PROFILE:
                self._publish_online_update(exclude_connection_id=connection_id)
            return

        if snapshot.connection_state is not ConnectionState.CONNECTED:
            return

        if not completion.succeeded:
            outcome = CommandOutcome.err(completion.error_code)
        elif pending.command is ClientCommand.REGISTER:
            outcome = CommandOutcome.ok(completion.copy_data())
        else:
            try:
                if pending.command is ClientCommand.LOGIN:
                    outcome = self._open_account_session(connection_id, completion.copy_data())
                else:
                    outcome = self._open_guest(connection_id, pending.name)
            except CommandRejected as error:
                outcome = CommandOutcome.err(error.code)
        self._publisher.publish_reply(connection_id, pending.command, pending.request_id, outcome)
        if outcome.status is DispatchStatus.OK and pending.command in (ClientCommand.LOGIN, ClientCommand.GUEST):
            self._publish_online_update(exclude_connection_id=connection_id)

    def _on_connected(self, event: ApplicationEvent) -> None:
        self._sessions.connected(event.connection_id)

    def _on_disconnect(self, event: ApplicationEvent) -> None:
        self._forget_connection(
            event.connection_id, reason="DISCONNECTED", now_ns=event.received_at_ns,
        )

    def _forget_connection(
        self, connection_id: str, *, reason: str = "DISCONNECTED", now_ns: int | None = None,
    ) -> None:
        self._heartbeats.pop(connection_id, None)
        identity = self._sessions.disconnected(connection_id)
        if identity is not None:
            self._clear_guest_ghosts(identity.session_id)
            self._cancel_active_practice(identity.session_id)
            self._remove_room_membership(
                identity.session_id, reason=reason, now_ns=now_ns,
            )
            if identity.session_id is not None:
                self._publish_online_update(exclude_connection_id=connection_id)

    def _close(self, connection_id: str, reason: str) -> None:
        # Suppress queued commands while the supervisor closes the socket.
        self._forget_connection(connection_id)
        self.lifecycle.request_disconnect(connection_id, reason)

    def _on_command(self, event: ApplicationEvent) -> None:
        connection_id = event.connection_id
        if self._sessions.lookup_connection(connection_id) is None:
            return
        command = event.payload.command
        if command is not ClientCommand.PONG:
            LOGGER.info("Received: id=%s, command=%s", connection_id, command.value)
        pending = self._pending_accounts.get(connection_id)
        if pending is not None and pending.request_id == event.payload.request_id:
            self._close(connection_id, "Duplicate in-flight request ID")
            return
        if not self._config.sessions_enabled:
            reason = diagnostic_rejection(command, event.payload.body.get("version"))
            if reason is not None:
                self._close(connection_id, reason)
                return
        self._dispatcher.handle_event(event)

    def _on_violation(self, event: ApplicationEvent) -> None:
        connection_id = event.connection_id
        if self._sessions.lookup_connection(connection_id) is not None:
            LOGGER.warning("Protocol violation: id=%s, error=%s",
                           connection_id, event.payload.code.name)
            self._close(connection_id, "Invalid protocol message")

    def _on_shutdown(self, event: ApplicationEvent) -> None:
        # Ingress was stopped at the barrier. Keep tracking transport state
        # until each final DISCONNECT arrives.
        LOGGER.debug("Network shutdown barrier processed: sequence=%s", event.sequence)

    def _admit_heartbeat_tick(self) -> None:
        """Post at most one tick to the same FIFO as incoming commands."""
        if self._heartbeat_tick_pending.is_set() or self.network.server.manager.count == 0:
            return
        now_ns = self._clock_ns()
        if now_ns < self._next_heartbeat_tick_ns:
            return
        self._next_heartbeat_tick_ns = now_ns + HEARTBEAT_TICK_NS
        draft = EventDraft(
            event_type=EventType.TIMER, connection_id=None,
            payload=TimerPayload("heartbeat", HEARTBEAT_TIMER, "server", 0, now_ns),
        )
        self._heartbeat_tick_pending.set()
        if not self._admission.admit(draft).accepted:
            self._heartbeat_tick_pending.clear()

    def _on_timer(self, event: ApplicationEvent) -> None:
        payload = event.payload
        if payload.timer_kind == HEARTBEAT_TIMER:
            try:
                now_ns = event.received_at_ns
                for connection_id, heartbeat in tuple(self._heartbeats.items()):
                    if now_ns >= heartbeat.expires_at_ns:
                        LOGGER.info("Heartbeat timeout: id=%s", connection_id)
                        self._close(connection_id, "Heartbeat timeout")
                    elif now_ns >= heartbeat.next_ping_ns:
                        ping_id = uuid4().hex
                        heartbeat.next_ping_ns = self._clock_ns() + self._ping_interval_ns
                        report = self._publisher.publish_unicast(
                            connection_id, ServerMessage.PING, {"ping_id": ping_id},
                        )
                        if report.queued_count:
                            self._sessions.set_pending_ping(connection_id, ping_id)
            finally:
                self._heartbeat_tick_pending.clear()
            return

        if payload.timer_kind == ROOM_WAIT_TIMER:
            self._handle_room_wait_timer(payload, now_ns=event.received_at_ns)
            return

        if payload.timer_kind == RACE_COUNTDOWN_TIMER:
            self._handle_countdown_timer(payload, now_ns=event.received_at_ns)
            return

        if payload.timer_kind == RACE_TIMEOUT_TIMER:
            self._handle_race_timeout_timer(payload)
            return

        if payload.timer_kind == RACE_BATCH_TIMER:
            self._handle_race_batch_timer(payload, now_ns=event.received_at_ns)
            return

        if payload.timer_kind == PRACTICE_COUNTDOWN_TIMER:
            self._handle_practice_countdown_timer(payload, now_ns=event.received_at_ns)
            return

        if payload.timer_kind == PRACTICE_TIMEOUT_TIMER:
            self._handle_practice_timeout_timer(payload)
            return

        self._unexpected_event(event)

    def _handle_practice_countdown_timer(self, payload: TimerPayload, *, now_ns: int) -> None:
        effect = self._practice_engine.advance_countdown(
            payload.target_id, payload.generation, now_ns=now_ns,
        )
        if isinstance(effect, PracticeCountdownTickEffect):
            self._publisher.publish_unicast(
                effect.connection_id,
                ServerMessage.PRACTICE_COUNTDOWN,
                {"practice_id": effect.practice_id, "seconds": effect.seconds},
            )
            self._scheduler.schedule(
                timer_kind=PRACTICE_COUNTDOWN_TIMER,
                target_id=effect.practice_id,
                generation=effect.generation,
                delay_ns=COUNTDOWN_TICK_NS,
                base_ns=now_ns,
            )
        elif isinstance(effect, PracticeStartedEffect):
            self._publisher.publish_unicast(
                effect.connection_id,
                ServerMessage.PRACTICE_GO,
                {"practice_id": effect.practice_id, "time_limit": effect.time_limit},
            )
            self._scheduler.schedule(
                timer_kind=PRACTICE_TIMEOUT_TIMER,
                target_id=effect.practice_id,
                generation=effect.generation,
                delay_ns=int(self._practice_engine.timeout_seconds * NANOSECONDS_PER_SECOND),
                base_ns=now_ns,
            )

    def _handle_practice_timeout_timer(self, payload: TimerPayload) -> None:
        effect = self._practice_engine.handle_timeout(payload.target_id, payload.generation)
        if effect is None:
            return
        self._publisher.publish_unicast(
            effect.connection_id,
            ServerMessage.PRACTICE_TIMEOUT,
            {"practice_id": effect.practice_id},
        )

    def _handle_room_wait_timer(self, payload: TimerPayload, *, now_ns: int) -> None:
        room_id = payload.target_id
        room_entry = self._rooms.get(room_id)
        if room_entry is None:
            return
        snapshot = room_entry.snapshot
        if (
            snapshot.state is not RoomState.WAITING
            or self._room_service.wait_generation(room_id) != payload.generation
            or len(snapshot.members) < MIN_ROOM_PLAYERS
        ):
            return
        text = self._texts.select_random(snapshot.difficulty)
        if text is None:
            LOGGER.warning("No active text for difficulty=%s; room=%s stays WAITING",
                           snapshot.difficulty.value, room_id)
            self._room_service.clear_wait_timer(room_id)
            current = self._room_service.snapshot_at(room_id, now_ns) or snapshot
            self._publisher.publish_room(room_id, ServerMessage.ROOM_UPDATE, current.to_payload())
            return
        race = self._race_engine.start_countdown(
            snapshot, text, identities=self._room_identities(snapshot),
        )
        self._room_service.begin_countdown(room_id)
        self._broadcast_countdown_started(race, now_ns=now_ns)

    def _handle_countdown_timer(self, payload: TimerPayload, *, now_ns: int) -> None:
        effect = self._race_engine.advance_countdown(
            payload.target_id, payload.generation, now_ns=now_ns,
        )
        if isinstance(effect, CountdownTickEffect):
            self._publisher.publish_race(
                effect.race_id,
                ServerMessage.COUNTDOWN,
                {"race_id": effect.race_id, "seconds": effect.seconds},
            )
            self._scheduler.schedule(
                timer_kind=RACE_COUNTDOWN_TIMER,
                target_id=effect.race_id,
                generation=effect.generation,
                delay_ns=COUNTDOWN_TICK_NS,
                base_ns=now_ns,
            )
        elif isinstance(effect, RaceStartedEffect):
            room = self._room_service.begin_racing(effect.room_id)
            if room is not None:
                self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, room.to_payload())
            self._publisher.publish_race(
                effect.race_id,
                ServerMessage.GO,
                {"race_id": effect.race_id, "time_limit": effect.time_limit},
            )
            self._scheduler.schedule(
                timer_kind=RACE_TIMEOUT_TIMER,
                target_id=effect.race_id,
                generation=effect.generation,
                delay_ns=int(self._race_engine.race_timeout_seconds * NANOSECONDS_PER_SECOND),
                base_ns=now_ns,
            )
            self._scheduler.schedule(
                timer_kind=RACE_BATCH_TIMER,
                target_id=effect.race_id,
                generation=effect.generation,
                delay_ns=self._progress_interval_ns,
                base_ns=now_ns,
            )

    def _handle_race_batch_timer(self, payload: TimerPayload, *, now_ns: int) -> None:
        race = self._race_engine.race_by_id(payload.target_id)
        if race is None or race.state is not RaceState.RACING or race.generation != payload.generation:
            return
        self._publisher.publish_race(
            race.race_id,
            ServerMessage.RACE,
            self._progress_service.build_snapshot(race).to_payload(),
        )
        self._scheduler.schedule(
            timer_kind=RACE_BATCH_TIMER,
            target_id=race.race_id,
            generation=race.generation,
            delay_ns=self._progress_interval_ns,
            base_ns=now_ns,
        )

    def _handle_race_timeout_timer(self, payload: TimerPayload) -> None:
        effect = self._race_engine.handle_timeout(payload.target_id, payload.generation)
        if effect is None:
            return
        self._finalize_finished_race(effect)

    def _finalize_finished_race(
        self, effect: RaceFinishedEffect, *, publish_room: bool = True,
    ) -> None:
        self._scheduler.cancel(timer_kind=RACE_TIMEOUT_TIMER, target_id=effect.race_id)
        self._scheduler.cancel(timer_kind=RACE_BATCH_TIMER, target_id=effect.race_id)
        self._progress_service.clear_race(effect.race_id)
        room = self._room_service.finish_race(effect.room_id)
        if publish_room and room is not None:
            self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, room.to_payload())
        self._publisher.publish_race(
            effect.race_id, ServerMessage.RESULT, effect.results.to_payload(),
        )
        self._persist_finished_race(effect.race_id)

    def _persist_finished_race(self, race_id: str) -> None:
        if self._db_writer is None:
            return
        race = self._race_engine.race_by_id(race_id)
        if race is None:
            return
        player_records = tuple(
            PlayerResultRecord(
                session_id=participant.session_id,
                account_id=participant.account_id,
                status=participant.state,
                rank=participant.rank,
                correct_chars=participant.correct_chars,
                duration_ns=participant.duration_ns,
                finished_at=participant.finished_at_utc,
                dnf_reason=participant.dnf_reason,
            )
            for participant in race.participants.values()
            if participant.role is Role.PLAYER and participant.account_id is not None
        )
        if not player_records:
            return
        now_utc = datetime.now(UTC)
        job = RacePersistenceJob(
            job_id=uuid4().hex,
            race_id=race.race_id,
            text_version_id=race.text.text_version_id,
            started_at=race.started_at_utc or now_utc,
            ended_at=race.ended_at_utc or now_utc,
            participant_count=len(race.participants),
            end_reason=race.end_reason or "ALL_TERMINAL",
            player_results=player_records,
            player_session_ids=tuple(record.session_id for record in player_records),
        )
        self._pending_persistence[job.job_id] = job
        if not self._db_writer.submit(job):
            del self._pending_persistence[job.job_id]
            self._notify_save_status(job, PersistenceState.FAILED)

    def _save_persistence_job(self, job: RacePersistenceJob | PracticePersistenceJob) -> None:
        if isinstance(job, PracticePersistenceJob):
            self._race_repo.save_solo_result(job)
        else:
            self._race_repo.save_race_results(job)

    def _on_persistence_completed(self, event: ApplicationEvent) -> None:
        completion = event.payload
        job = self._pending_persistence.pop(completion.job_id, None)
        if job is None:
            return
        if isinstance(job, PracticePersistenceJob):
            if not completion.succeeded:
                LOGGER.warning("Solo practice persistence failed: practice=%s", job.practice_id)
            return
        status = PersistenceState.SAVED if completion.succeeded else PersistenceState.FAILED
        self._notify_save_status(job, status)

    def _notify_save_status(self, job: RacePersistenceJob, status: PersistenceState) -> None:
        payload = {"race_id": job.race_id, "status": status.value}
        for session_id in job.player_session_ids:
            identity = self._sessions.lookup_session(session_id)
            if identity is not None:
                self._publisher.publish_unicast(
                    identity.connection_id, ServerMessage.SAVE_STATUS, payload,
                )

    @staticmethod
    def _unexpected_event(event: ApplicationEvent) -> None:
        raise RuntimeError(f"Unexpected diagnostic event: {event.event_type.name}")

    def _start_service(self, name: str, serve: Callable[[], None], ready: Event) -> None:
        def run_service() -> None:
            try:
                serve()
            except Exception:
                self._producer_failed.set()
                LOGGER.exception("%s service failed", name)
                self.request_shutdown()

        thread = Thread(target=run_service, name=f"{name.lower()}-service")
        self._threads.append(thread)
        thread.start()
        deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
        while thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if ready.wait(min(remaining, POLL_INTERVAL)) and thread.is_alive():
                return
        raise RuntimeError(f"{name} service failed to become ready")

    def _start_producers(self) -> None:
        if self._accounts is not None:
            try:
                self._accounts.initialize()
            except (AccountStoreUnavailable, AccountConstraintViolation):
                LOGGER.error("Could not initialize account database. Check connection settings and schema.")
                raise
        if self._race_repo is not None:
            try:
                self._race_repo.initialize()
                if not self._custom_text_provider:
                    passages = self._race_repo.load_active_passages()
                    if passages:
                        self._texts = TextProvider(passages)
            except (RaceStoreUnavailable, RaceConstraintViolation):
                LOGGER.error("Could not initialize race and typing text tables.")
                raise
        if self._db_writer is not None:
            self._db_writer.start()
            if not self._db_writer.ready.wait(STARTUP_TIMEOUT_SECONDS):
                raise RuntimeError("DB writer failed to become ready")
        self._scheduler.start()
        if not self._scheduler.ready.wait(STARTUP_TIMEOUT_SECONDS):
            raise RuntimeError("Scheduler service failed to become ready")
        self._start_service("TCP", self.network.serve_forever, self.network.server.ready)
        if self._config.udp_port is not None:
            _, tcp_port = self.network.server.bound_address
            self._discovery = UDPDiscoveryServer(
                host=self._config.host,
                udp_port=self._config.udp_port,
                tcp_port=tcp_port,
                server_name=self._config.server_name,
                loss=self._config.loss,
            )
            self._start_service("UDP", self._discovery.serve_forever, self._discovery.ready)

    def _stop_ingress(self) -> None:
        self.network.stop_ingress()
        if self._discovery is not None:
            self._discovery.stop()
        self._scheduler.stop_ingress()

    def _quiesce_producers(self, timeout: float) -> bool:
        self.network.stop()
        self._scheduler.stop()
        if self._db_writer is not None:
            self._db_writer.stop()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            if thread.ident is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        scheduler_quiesced = self._scheduler.join(max(0.0, deadline - time.monotonic()))
        db_quiesced = (
            self._db_writer.join(max(0.0, deadline - time.monotonic()))
            if self._db_writer is not None else True
        )
        return scheduler_quiesced and db_quiesced and not any(thread.is_alive() for thread in self._threads)

    def request_shutdown(self) -> None:
        """Wake the supervisor and stop on its thread."""
        self.lifecycle.request_shutdown()
        self._shutdown_requested.set()

    def run(self) -> bool:
        """Supervise startup and shutdown from the constructing thread."""
        if not self.lifecycle.start():
            return False
        try:
            LOGGER.info("NETWORK SERVICES READY")
            self.ready.set()
            while self.lifecycle.poll():
                if any(not thread.is_alive() for thread in self._threads):
                    self._producer_failed.set()
                    LOGGER.error("Network service stopped unexpectedly")
                    self.request_shutdown()
                    break
                if self._config.sessions_enabled:
                    self._admit_heartbeat_tick()
                self._shutdown_requested.wait(POLL_INTERVAL)
        except KeyboardInterrupt:
            LOGGER.info("Shutdown requested by user")
            self.request_shutdown()
        finally:
            report = self.lifecycle.shutdown()
        clean = report.clean and not self._producer_failed.is_set()
        if clean:
            LOGGER.info("NETWORK SERVICES STOPPED")
        return clean
