"""LTM15 - VietType Race: N05.4 command dispatcher.
Author: Nguyen

Routes are a proposed integration contract, not implemented services or RBAC.
All calls run on the coordinator owner thread. Authorization is mandatory.
Expected business rejection is explicit; unexpected exceptions escape to the
coordinator's fail-fast boundary. No socket, database or wire encoding here.
"""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from types import MappingProxyType
from typing import Final

from common.commands import ClientCommand, requires_request_id
from common.error_codes import DraftErrorCode
from common.validators import is_identifier
from server.application.events import ApplicationEvent, CommandPayload, EventType


class ServiceRoute(StrEnum):
    SESSION = "SESSION"
    AUTH = "AUTH"
    PLAYER = "PLAYER"
    LOBBY = "LOBBY"
    ROOM = "ROOM"
    RACE = "RACE"
    PROGRESS = "PROGRESS"
    CHAT = "CHAT"
    RANKING = "RANKING"
    TEXT_ADMIN = "TEXT_ADMIN"
    STATISTICS = "STATISTICS"
    ACCOUNT_ADMIN = "ACCOUNT_ADMIN"
    PRACTICE = "PRACTICE"


# Explicit grouping: adding a ClientCommand requires reviewing its route.
_GROUPS = {
    ServiceRoute.SESSION: (ClientCommand.HELLO, ClientCommand.QUIT, ClientCommand.PONG),
    ServiceRoute.AUTH: (ClientCommand.REGISTER, ClientCommand.LOGIN,
                        ClientCommand.GUEST, ClientCommand.LOGOUT),
    ServiceRoute.PLAYER: (ClientCommand.GET_PROFILE, ClientCommand.UPDATE_PROFILE,
                          ClientCommand.CHANGE_PASSWORD),
    ServiceRoute.LOBBY: (ClientCommand.LIST_ONLINE, ClientCommand.LIST_ROOMS),
    ServiceRoute.ROOM: (ClientCommand.CREATE, ClientCommand.JOIN, ClientCommand.LEAVE,
                        ClientCommand.GET_ROOM, ClientCommand.SET_DIFFICULTY,
                        ClientCommand.READY, ClientCommand.UNREADY, ClientCommand.REPLAY),
    ServiceRoute.RACE: (ClientCommand.FINISH, ClientCommand.GET_RESULT),
    ServiceRoute.PROGRESS: (ClientCommand.PROGRESS,),
    ServiceRoute.CHAT: (ClientCommand.CHAT_ROOM, ClientCommand.CHAT_PRIVATE, ClientCommand.CHAT_GLOBAL),
    ServiceRoute.RANKING: (ClientCommand.GET_HISTORY, ClientCommand.GET_RACE_DETAIL,
                           ClientCommand.GET_RECORDS, ClientCommand.GET_LEADERBOARD,
                           ClientCommand.GET_PERFORMANCE),
    ServiceRoute.TEXT_ADMIN: (ClientCommand.LIST_TEXTS, ClientCommand.GET_TEXT,
                              ClientCommand.ADD_TEXT, ClientCommand.UPDATE_TEXT,
                              ClientCommand.SET_TEXT_STATUS),
    ServiceRoute.STATISTICS: (ClientCommand.GET_STATS,),
    ServiceRoute.ACCOUNT_ADMIN: (ClientCommand.LIST_ACCOUNTS, ClientCommand.SET_ACCOUNT_STATUS),
    ServiceRoute.PRACTICE: (ClientCommand.PRACTICE_START, ClientCommand.PRACTICE_FINISH,
                            ClientCommand.PRACTICE_CANCEL, ClientCommand.GET_PRACTICE_HISTORY),
}


def _build_routes() -> Mapping[ClientCommand, ServiceRoute]:
    routes = {}
    for route, commands in _GROUPS.items():
        for command in commands:
            if command in routes:
                raise RuntimeError("Duplicate command route.")
            routes[command] = route
    if set(routes) != set(ClientCommand):
        raise RuntimeError("Command route coverage is incomplete.")
    return MappingProxyType(routes)


COMMAND_ROUTES: Final = _build_routes()


def route_for(command: ClientCommand) -> ServiceRoute:
    if type(command) is not ClientCommand:
        raise ValueError("Expected ClientCommand.")
    return COMMAND_ROUTES[command]


class DispatchStatus(StrEnum):
    OK = "OK"
    ERR = "ERR"
    DEFERRED = "DEFERRED"
    NO_REPLY = "NO_REPLY"


class CommandRejected(Exception):
    """Expected rejection from authorization or a business handler.

    Carries an error code only. A publisher will choose a safe
    public message and finalized wire code. Do not attach credentials here.
    """
    def __init__(self, code: DraftErrorCode) -> None:
        if type(code) is not DraftErrorCode:
            raise ValueError("Expected DraftErrorCode.")
        self.code = code
        super().__init__(code.name)


class DispatchContractError(RuntimeError):
    """A programming/integration error, not a client business rejection."""


# Detached immutable result snapshots. Limit nesting, reject arbitrary
# objects and non-finite numbers. Wire byte limits are Publisher's job.
MAX_RESULT_DEPTH: Final[int] = 32


def _freeze(value: object, depth: int = 0) -> object:
    if depth > MAX_RESULT_DEPTH:
        raise ValueError("Result nesting is too deep.")
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        if not isfinite(value):
            raise ValueError("Non-finite result number.")
        return value
    if type(value) is str:
        if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("Invalid result Unicode.")
        return value
    if type(value) in (dict, MappingProxyType):
        result = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Result keys must be strings.")
            _freeze(key, depth + 1)
            result[key] = _freeze(item, depth + 1)
        return MappingProxyType(result)
    if type(value) in (list, tuple):
        return tuple(_freeze(item, depth + 1) for item in value)
    raise ValueError("Result must be JSON-compatible.")


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    status: DispatchStatus
    data: Mapping[str, object] | None = field(default=None, repr=False)
    error_code: DraftErrorCode | None = None
    job_id: str | None = None

    def __post_init__(self) -> None:
        if type(self.status) is not DispatchStatus:
            raise ValueError("Expected DispatchStatus.")
        if self.status is DispatchStatus.OK:
            if type(self.data) not in (dict, MappingProxyType) or self.error_code is not None or self.job_id is not None:
                raise ValueError("OK requires only a result object.")
            object.__setattr__(self, "data", _freeze(self.data))
        elif self.status is DispatchStatus.ERR:
            if type(self.error_code) is not DraftErrorCode or self.data is not None or self.job_id is not None:
                raise ValueError("ERR requires only an internal error code.")
        elif self.status is DispatchStatus.DEFERRED:
            if not is_identifier(self.job_id) or self.data is not None or self.error_code is not None:
                raise ValueError("DEFERRED requires only a job identifier.")
        elif any(v is not None for v in (self.data, self.error_code, self.job_id)):
            raise ValueError("NO_REPLY cannot carry extra fields.")

    @classmethod
    def ok(cls, data: dict[str, object]) -> "CommandOutcome":
        return cls(DispatchStatus.OK, data=data)

    @classmethod
    def err(cls, code: DraftErrorCode) -> "CommandOutcome":
        return cls(DispatchStatus.ERR, error_code=code)

    @classmethod
    def deferred(cls, job_id: str) -> "CommandOutcome":
        return cls(DispatchStatus.DEFERRED, job_id=job_id)

    @classmethod
    def no_reply(cls) -> "CommandOutcome":
        return cls(DispatchStatus.NO_REPLY)

    def copy_data(self) -> dict[str, object] | None:
        """Return a detached JSON object suitable for later encoding."""
        return _thaw(self.data) if self.data is not None else None


@dataclass(frozen=True, slots=True)
class CommandContext:
    """Trusted event metadata plus immutable client payload.

    Identity/role are resolved from connection_id by the authorization adapter,
    never taken from a client-supplied field. received_at_ns is admission time.
    """
    sequence: int
    received_at_ns: int
    connection_id: str
    payload: CommandPayload
    route: ServiceRoute

    @property
    def command(self) -> ClientCommand:
        return self.payload.command

    @property
    def request_id(self) -> str | None:
        return self.payload.request_id

    @property
    def expects_reply(self) -> bool:
        return requires_request_id(self.command)


@dataclass(frozen=True, slots=True)
class DispatchResult:
    context: CommandContext
    outcome: CommandOutcome

    @property
    def should_reply(self) -> bool:
        """One-way commands never produce a correlated OK/ERR."""
        return (self.context.expects_reply and self.outcome.status in
                (DispatchStatus.OK, DispatchStatus.ERR))


CommandHandler = Callable[[CommandContext], CommandOutcome]
AuthorizationGuard = Callable[[CommandContext], None]
OwnerGuard = Callable[[], None]
ResultSink = Callable[[DispatchResult], None]


class CommandDispatcher:
    """Static registry of command handlers, composed before startup.

    Missing handlers are disabled, not implicitly successful. Authorization
    runs before handler lookup, including disabled routes. The guard must
    return None to allow or raise CommandRejected to deny. A false boolean is
    a contract error, never accidental permission. No default allow policy.

    dispatch() returns an internal outcome. handle_event() adapts it to the
    Coordinator's Callable[[ApplicationEvent], None] contract, delivering
    exactly one result to the injected sink (including deferred/no-reply).
    All callbacks must be short and nonblocking on the coordinator thread.
    """
    def __init__(self, handlers: Mapping[ClientCommand, CommandHandler], *,
                 authorize: AuthorizationGuard, assert_owner: OwnerGuard,
                 on_result: ResultSink) -> None:
        if not isinstance(handlers, Mapping):
            raise TypeError("handlers must be a mapping.")
        copied = dict(handlers)
        if any(type(command) is not ClientCommand or not callable(handler)
               for command, handler in copied.items()):
            raise ValueError("Invalid command handler registry.")
        if not all(callable(callback) for callback in (authorize, assert_owner, on_result)):
            raise ValueError("Authorization, owner guard and result sink are required.")
        self._handlers = MappingProxyType(copied)
        self._authorize = authorize
        self._assert_owner = assert_owner
        self._on_result = on_result

    @property
    def registered_commands(self) -> frozenset[ClientCommand]:
        return frozenset(self._handlers)

    def dispatch(self, event: ApplicationEvent) -> DispatchResult:
        # Guard before any authorization or service side effects.
        self._assert_owner()
        if (type(event) is not ApplicationEvent or event.event_type is not EventType.COMMAND
                or type(event.payload) is not CommandPayload or event.connection_id is None):
            raise DispatchContractError("Expected an admitted COMMAND event.")
        context = CommandContext(event.sequence, event.received_at_ns,
                                 event.connection_id, event.payload,
                                 route_for(event.payload.command))
        if context.expects_reply != (context.request_id is not None):
            raise DispatchContractError("Request ID does not match command class.")
        try:
            if self._authorize(context) is not None:
                raise DispatchContractError("Authorization guard must return None or reject.")
            handler = self._handlers.get(context.command)
            if handler is None:
                raise CommandRejected(DraftErrorCode.FEATURE_DISABLED)
            outcome = handler(context)
        except CommandRejected as error:
            outcome = CommandOutcome.err(error.code)

        if type(outcome) is not CommandOutcome:
            raise DispatchContractError("Handler must return CommandOutcome.")
        if context.expects_reply and outcome.status is DispatchStatus.NO_REPLY:
            raise DispatchContractError("Tracked request cannot silently omit its outcome.")
        if not context.expects_reply and outcome.status in (DispatchStatus.OK, DispatchStatus.DEFERRED):
            raise DispatchContractError("One-way handler must return NO_REPLY or internal ERR.")
        return DispatchResult(context, outcome)

    def handle_event(self, event: ApplicationEvent) -> None:
        """Adapter registered for EventType.COMMAND; never retries a handler."""
        result = self.dispatch(event)
        self._on_result(result)
