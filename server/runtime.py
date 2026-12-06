"""Compose the TCP/UDP services and the application lifecycle."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Event, Thread
from uuid import uuid4

from common.commands import ClientCommand, ServerMessage
from common.constants import HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_TIMEOUT_SECONDS, PROTOCOL_VERSION
from common.enums import ActivityState, ConnectionState, Difficulty, Role, RoomType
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
from server.application.session_registry import SessionRegistry
from server.application.worker_pool import (
    BackgroundWorkerPool, JobDraft, JobSubmitStatus, WorkerJob, WorkerJobRejected,
)
from server.business.auth.passwords import PASSWORD_ITERATIONS, derive_password, verify_password
from server.business.lobby.lobby_service import LobbyService
from server.business.room.room_registry import RoomRegistry
from server.business.room.room_service import RoomService
from server.config import ServerConfig
from server.network.udp_discovery import UDPDiscoveryServer
from server.repositories.account_repository import (
    AccountConstraintViolation, AccountRepository, AccountStoreUnavailable,
)

LOGGER = logging.getLogger(__name__)

_ROOM_CHANGING_COMMANDS = frozenset({
    ClientCommand.READY, ClientCommand.UNREADY, ClientCommand.SET_DIFFICULTY,
})
STARTUP_TIMEOUT_SECONDS = 5.0
DIAGNOSTIC_MODE = "NETWORK_SMOKE_TEST"
NANOSECONDS_PER_SECOND = 1_000_000_000
HEARTBEAT_TICK_NS = 100_000_000
HEARTBEAT_TIMER = "HEARTBEAT"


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


@dataclass(slots=True)
class _Heartbeat:
    next_ping_ns: int
    expires_at_ns: int


class ServerRuntime:
    """Run the VTRP diagnostic or account application on the coordinator."""

    def __init__(
        self, config: ServerConfig, *, clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._config = config
        self._clock_ns = clock_ns
        self._admission = EventAdmission(clock_ns=clock_ns)
        self.network = NetworkAdapter(config, self._admission)
        self._discovery: UDPDiscoveryServer | None = None
        self._threads: list[Thread] = []
        self._producer_failed = Event()
        self._shutdown_requested = Event()
        self.ready = Event()
        self._accounts = AccountRepository() if config.postgres_accounts else None
        self._pending_accounts: dict[str, _PendingAccountRequest] = {}
        self._reserved_names: set[str] = set()
        self._heartbeats: dict[str, _Heartbeat] = {}
        self._ping_interval_ns = int(HEARTBEAT_INTERVAL_SECONDS * NANOSECONDS_PER_SECOND)
        self._pong_timeout_ns = int(HEARTBEAT_TIMEOUT_SECONDS * NANOSECONDS_PER_SECOND)
        self._heartbeat_tick_pending = Event()
        self._next_heartbeat_tick_ns = 0

        handlers = {
            EventType.CONNECTED: self._on_connected,
            EventType.DISCONNECT: self._on_disconnect,
            EventType.COMMAND: self._on_command,
            EventType.PROTOCOL_VIOLATION: self._on_violation,
            EventType.SHUTDOWN: self._on_shutdown,
            EventType.TIMER: self._on_timer,
            EventType.WORKER_COMPLETED: self._on_account_completed,
            EventType.PERSISTENCE_COMPLETED: self._unexpected_event,
        }
        self._coordinator = ApplicationCoordinator(self._admission, handlers)
        self._sessions = SessionRegistry(assert_owner=self._coordinator.assert_owner_thread)
        self._rooms = RoomRegistry(assert_owner=self._coordinator.assert_owner_thread)
        self._lobby = LobbyService(self._rooms)
        self._room_service = RoomService(self._rooms)
        self._account_worker = None
        if self._accounts is not None:
            self._account_worker = BackgroundWorkerPool(
                self._admission,
                {
                    ClientCommand.REGISTER.value: self._store_player,
                    ClientCommand.GUEST.value: self._check_nickname,
                    ClientCommand.LOGIN.value: self._verify_login,
                },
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
            }
            if self._account_worker is not None:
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
            return identity
        return replace(
            identity, activity=ActivityState.IN_ROOM, room_id=room.room_id,
            room_state=room.state, is_host=room.host_id == identity.session_id,
        )

    def _resolve_audience(
        self, audience: Audience, room_id: str | None, _message: ServerMessage,
    ) -> tuple[str, ...]:
        if audience is not Audience.ROOM or room_id is None:
            return ()
        room = self._rooms.get(room_id)
        if room is None:
            return ()
        return tuple(
            identity.connection_id
            for member in room.snapshot.members
            if (identity := self._sessions.lookup_session(member.id)) is not None
        )

    def _publish_command_result(self, result: DispatchResult) -> None:
        self._publisher.handle_result(result)
        if result.outcome.status is not DispatchStatus.OK:
            return
        command = result.context.command
        if command is ClientCommand.JOIN:
            snapshot = result.outcome.copy_data()
            self._publisher.publish_room(snapshot["room_id"], ServerMessage.ROOM_UPDATE, snapshot)
        elif command in _ROOM_CHANGING_COMMANDS:
            # These replies are small (ready flag / room snapshot); the whole room gets the new snapshot.
            room = self._room_service.room_for(self._room_member(result.context.connection_id).id)
            if room is not None:
                self._publisher.publish_room(room.room_id, ServerMessage.ROOM_UPDATE, room.to_payload())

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
        if self._account_worker is None:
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
        snapshot = self._room_service.join(
            self._room_member(context.connection_id), body["room_id"], body.get("password"),
        )
        return CommandOutcome.ok(snapshot.to_payload())

    def _get_room(self, context: CommandContext) -> CommandOutcome:
        member = self._room_member(context.connection_id)
        room = self._room_service.room_for(member.id)
        return CommandOutcome.ok(room.to_payload())

    def _leave_room(self, context: CommandContext) -> CommandOutcome:
        self._remove_room_membership(self._room_member(context.connection_id).id)
        return CommandOutcome.ok({})

    def _ready(self, context: CommandContext) -> CommandOutcome:
        self._room_service.set_ready(self._room_member(context.connection_id).id, True)
        return CommandOutcome.ok({"ready": True})

    def _unready(self, context: CommandContext) -> CommandOutcome:
        self._room_service.set_ready(self._room_member(context.connection_id).id, False)
        return CommandOutcome.ok({"ready": False})

    def _set_difficulty(self, context: CommandContext) -> CommandOutcome:
        snapshot = self._room_service.set_difficulty(
            self._room_member(context.connection_id).id,
            Difficulty(context.payload.body["difficulty"]),
        )
        return CommandOutcome.ok(snapshot.to_payload())

    def _remove_room_membership(self, session_id: str | None) -> None:
        room = self._room_service.leave(session_id)
        if room is not None:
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
        self._remove_room_membership(identity.session_id)
        return CommandOutcome.ok({})

    def _quit(self, context: CommandContext) -> CommandOutcome:
        self._forget_connection(context.connection_id)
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

    def _on_account_completed(self, event: ApplicationEvent) -> None:
        connection_id = event.connection_id
        completion = event.payload
        pending = self._pending_accounts.get(connection_id)
        if (pending is None or pending.job_id != completion.job_id
                or pending.command.value != completion.operation
                or completion.session_generation != 0):
            raise DispatchContractError("Account completion does not match its pending request.")

        del self._pending_accounts[connection_id]
        if pending.command in (ClientCommand.REGISTER, ClientCommand.GUEST):
            self._reserved_names.remove(canonical_name(pending.name))
        snapshot = self._sessions.lookup_connection(connection_id)
        if snapshot is None or snapshot.connection_state is not ConnectionState.CONNECTED:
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

    def _on_connected(self, event: ApplicationEvent) -> None:
        self._sessions.connected(event.connection_id)

    def _on_disconnect(self, event: ApplicationEvent) -> None:
        self._forget_connection(event.connection_id)

    def _forget_connection(self, connection_id: str) -> None:
        self._heartbeats.pop(connection_id, None)
        identity = self._sessions.disconnected(connection_id)
        if identity is not None:
            self._remove_room_membership(identity.session_id)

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
        if event.payload.timer_kind != HEARTBEAT_TIMER:
            self._unexpected_event(event)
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
                LOGGER.error("Could not initialize PostgreSQL accounts. Check connection settings and schema.")
                raise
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

    def _quiesce_producers(self, timeout: float) -> bool:
        self.network.stop()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            if thread.ident is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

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
