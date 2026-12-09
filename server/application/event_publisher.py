"""LTM15 - VietType Race: N05.6 outbound event publisher.
Author: Nguyen

Coordinator-owned routing and nonblocking queue admission. Audience lookup
must use current trusted business state, never client-provided recipient lists.
A queued frame is not a delivery acknowledgement. No socket I/O here.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final
from weakref import WeakSet

from common.commands import ClientCommand, ServerMessage, requires_request_id
from common.error_codes import ErrorCode
from common.protocol import encode_error, encode_message
from common.validators import is_identifier
from server.application.command_dispatcher import CommandOutcome, DispatchResult, DispatchStatus
from server.network.connection import Connection, EnqueueResult
from server.network.connection_manager import ConnectionManager


class Audience(StrEnum):
    UNICAST = "UNICAST"
    ROOM = "ROOM"
    RACE = "RACE"
    PARTICIPANTS = "PARTICIPANTS"
    LOBBY = "LOBBY"
    ALL_CONNECTIONS = "ALL_CONNECTIONS"


_GROUPS = {
    Audience.UNICAST: (
        ServerMessage.PING, ServerMessage.SESSION_ENDED,
        ServerMessage.PRIVATE_MESSAGE, ServerMessage.SAVE_STATUS,
        ServerMessage.PRACTICE_TEXT, ServerMessage.PRACTICE_COUNTDOWN,
        ServerMessage.PRACTICE_GO, ServerMessage.PRACTICE_TIMEOUT,
    ),
    Audience.ROOM: (ServerMessage.ROOM_UPDATE, ServerMessage.MEMBER_EVENT,
                    ServerMessage.CHAT_MESSAGE),
    Audience.RACE: (ServerMessage.TEXT, ServerMessage.COUNTDOWN, ServerMessage.GO,
                    ServerMessage.RACE, ServerMessage.RESULT, ServerMessage.RACE_CANCELLED),
    Audience.PARTICIPANTS: (ServerMessage.ONLINE_UPDATE, ServerMessage.GLOBAL_MESSAGE),
    Audience.LOBBY: (ServerMessage.ROOM_LIST_CHANGED,),
    Audience.ALL_CONNECTIONS: (ServerMessage.SERVER_SHUTDOWN,),
}


def _build_scopes() -> Mapping[ServerMessage, Audience]:
    scopes = {}
    for audience, messages in _GROUPS.items():
        for message in messages:
            if message in scopes:
                raise RuntimeError("Duplicate publication scope.")
            scopes[message] = audience
    if set(scopes) != set(ServerMessage) - {ServerMessage.OK, ServerMessage.ERR}:
        raise RuntimeError("Incomplete server event scope coverage.")
    return MappingProxyType(scopes)


EVENT_SCOPES: Final = _build_scopes()


class DeliveryStatus(StrEnum):
    QUEUED = "QUEUED"
    MISSING = "MISSING"
    CLOSED = "CLOSED"
    FULL = "FULL"
    QUARANTINED = "QUARANTINED"


class SuppressionReason(StrEnum):
    DEFERRED = "DEFERRED"
    ONE_WAY = "ONE_WAY"


@dataclass(frozen=True, slots=True)
class RecipientResult:
    connection_id: str
    status: DeliveryStatus


@dataclass(frozen=True, slots=True)
class PublishReport:
    recipients: tuple[RecipientResult, ...] = ()
    suppressed: SuppressionReason | None = None

    @property
    def queued_count(self) -> int:
        return sum(item.status is DeliveryStatus.QUEUED for item in self.recipients)

    @property
    def failed_count(self) -> int:
        return len(self.recipients) - self.queued_count


# The resolver chooses an audience for the *specific message*, not merely
# for the resource. RESULT visibility may differ from TEXT/GO recipients.
AudienceResolver = Callable[[Audience, str | None, ServerMessage], tuple[str, ...]]
DisconnectRequester = Callable[[str, str], None]
OwnerGuard = Callable[[], None]

# Fixed public messages, never an exception's raw text or a request payload.
_SAFE_ERRORS: Final = MappingProxyType({
    ErrorCode.INVALID_STATE: "Invalid state",
    ErrorCode.VERSION_MISMATCH: "Protocol version mismatch",
    ErrorCode.INTERNAL_ERROR: "Internal error",
    ErrorCode.FEATURE_DISABLED: "Feature unavailable",
    ErrorCode.UNAUTHENTICATED: "Authentication required",
    ErrorCode.FORBIDDEN: "Permission denied",
    ErrorCode.INVALID_CREDENTIALS: "Invalid credentials",
    ErrorCode.USERNAME_EXISTS: "Username unavailable",
    ErrorCode.NICKNAME_EXISTS: "Nickname unavailable",
    ErrorCode.ALREADY_LOGGED_IN: "An active session already exists",
    ErrorCode.ACCOUNT_LOCKED: "Account unavailable",
    ErrorCode.INVALID_PASSWORD: "Invalid password",
    ErrorCode.ROOM_FULL: "Room is full",
    ErrorCode.DATABASE_UNAVAILABLE: "Database unavailable",
    ErrorCode.PERSISTENCE_FAILED: "Unable to save requested changes",
})


class EventPublisher:
    """Publish on the coordinator thread only.

    resolve_audience supplies immutable connection-ID snapshots from the
    relevant registry. Never use raw room membership as race entitlement.
    Unicast IDs must also be selected by a trusted handler (e.g. session
    resolution and generation check). This is routing, not an authorization
    substitute. For global shutdown, the network registry is used directly.

    request_disconnect must synchronously accept a bounded, nonblocking
    close request (or raise on failure). Lifecycle owns actual socket close
    and cleanup. A FULL recipient is immediately quarantined here, so later
    publications cannot pass a missing frame, even before physical close.
    Quarantine uses weak references and lasts for that Connection object.
    No automatic retries, snapshot coalescing, or wire-schema expansion.
    """

    def __init__(self, manager: ConnectionManager, *,
                 resolve_audience: AudienceResolver,
                 request_disconnect: DisconnectRequester,
                 assert_owner: OwnerGuard,
                 allow_draft_errors: bool = False) -> None:
        """Keep the legacy keyword available to existing callers."""
        if not isinstance(manager, ConnectionManager):
            raise TypeError("Expected ConnectionManager.")
        if not all(callable(fn) for fn in (resolve_audience, request_disconnect, assert_owner)):
            raise ValueError("Audience resolver, disconnect requester and owner guard are required.")
        if type(allow_draft_errors) is not bool:
            raise ValueError("allow_draft_errors must be bool.")
        self._manager = manager
        self._resolve_audience = resolve_audience
        self._request_disconnect = request_disconnect
        self._assert_owner = assert_owner
        self._quarantined: WeakSet[Connection] = WeakSet()

    @staticmethod
    def _identifier(value: object) -> None:
        if not is_identifier(value):
            raise ValueError("Invalid publication identifier.")

    @staticmethod
    def _validate_event(message: ServerMessage, payload: dict[str, object],
                        audience: Audience, resource_id: str | None = None) -> None:
        if type(message) is not ServerMessage or EVENT_SCOPES.get(message) is not audience:
            raise ValueError("Server message is not allowed for this audience.")
        if type(payload) is not dict or "req_id" in payload:
            raise ValueError("Server events require an object without req_id.")
        if audience in (Audience.ROOM, Audience.RACE):
            EventPublisher._identifier(resource_id)
            key = "room_id" if audience is Audience.ROOM else "race_id"
            if payload.get(key) != resource_id:
                raise ValueError("Event resource does not match publication scope.")

    def _recipient_ids(self, ids: tuple[str, ...]) -> tuple[str, ...]:
        if type(ids) is not tuple or len(ids) > self._manager.max_clients:
            raise ValueError("Expected a bounded immutable recipient snapshot.")
        for connection_id in ids:
            self._identifier(connection_id)
        return tuple(dict.fromkeys(ids))

    def _deliver(self, ids: tuple[str, ...], frame: bytes, *,
                 close_after: str | None = None) -> PublishReport:
        results = []
        for connection_id in ids:
            connection = self._manager.get(connection_id)
            if connection is None:
                status = DeliveryStatus.MISSING
            elif connection.is_closed:
                status = DeliveryStatus.CLOSED
            elif connection in self._quarantined:
                status = DeliveryStatus.QUARANTINED
            else:
                result = connection.enqueue(frame, close_after=close_after)
                if result is EnqueueResult.ACCEPTED:
                    status = DeliveryStatus.QUEUED
                elif result is EnqueueResult.CLOSED:
                    status = DeliveryStatus.CLOSED
                elif result is EnqueueResult.FULL:
                    self._quarantined.add(connection)
                    # Do not call Connection.close() on the coordinator: it
                    # performs socket shutdown/close. No queue-space wait.
                    if self._request_disconnect(connection_id, "Send queue full") is not None:
                        raise RuntimeError("Disconnect requester must return None or raise.")
                    status = DeliveryStatus.FULL
                else:
                    raise RuntimeError("Unknown network enqueue result.")
            results.append(RecipientResult(connection_id, status))
        return PublishReport(tuple(results))

    def publish_result(self, result: DispatchResult) -> PublishReport:
        """Send an immediate OK/ERR only to the originating connection."""
        self._assert_owner()
        if type(result) is not DispatchResult:
            raise TypeError("Expected DispatchResult.")
        context, outcome = result.context, result.outcome
        if context.expects_reply != (context.request_id is not None):
            raise ValueError("Request ID does not match command class.")
        if not context.expects_reply:
            self._identifier(context.connection_id)
            if outcome.status not in (DispatchStatus.NO_REPLY, DispatchStatus.ERR):
                raise ValueError("Invalid one-way outcome.")
            return PublishReport(suppressed=SuppressionReason.ONE_WAY)
        return self._publish_reply(
            context.connection_id, context.command, context.request_id, outcome,
        )

    def publish_reply(self, connection_id: str, command: ClientCommand,
                      request_id: str, outcome: CommandOutcome) -> PublishReport:
        """Publish from correlation metadata without retaining the request body."""
        self._assert_owner()
        return self._publish_reply(connection_id, command, request_id, outcome)

    def _publish_reply(self, connection_id: str, command: ClientCommand,
                       request_id: str, outcome: CommandOutcome) -> PublishReport:
        self._identifier(connection_id)
        self._identifier(request_id)
        if type(command) is not ClientCommand or not requires_request_id(command):
            raise ValueError("Tracked command required.")
        if type(outcome) is not CommandOutcome:
            raise TypeError("Expected CommandOutcome.")
        if outcome.status is DispatchStatus.DEFERRED:
            return PublishReport(suppressed=SuppressionReason.DEFERRED)
        if outcome.status is DispatchStatus.OK:
            frame = encode_message(ServerMessage.OK, {
                "req_id": request_id, "cmd": command.value, "data": outcome.copy_data(),
            })
        elif outcome.status is DispatchStatus.ERR:
            code = outcome.error_code
            frame = encode_error(code, request_id, command.value,
                                 _SAFE_ERRORS.get(code, "Request rejected"))
        else:
            raise ValueError("Tracked request requires OK, ERR or DEFERRED.")
        close_after = (
            "Client quit" if command is ClientCommand.QUIT and outcome.status is DispatchStatus.OK
            else None
        )
        return self._deliver((connection_id,), frame, close_after=close_after)

    def handle_result(self, result: DispatchResult) -> None:
        """Adapter for CommandDispatcher(on_result=publisher.handle_result)."""
        self.publish_result(result)

    def publish_unicast(self, connection_id: str, message: ServerMessage,
                        payload: dict[str, object]) -> PublishReport:
        self._assert_owner()
        self._identifier(connection_id)
        self._validate_event(message, payload, Audience.UNICAST)
        return self._deliver((connection_id,), encode_message(message, payload))

    def _publish_scoped(self, audience: Audience, resource_id: str | None,
                        message: ServerMessage, payload: dict[str, object]) -> PublishReport:
        self._validate_event(message, payload, audience, resource_id)
        # Encode and validate all targets before enqueuing anywhere.
        frame = encode_message(message, payload)
        ids = self._recipient_ids(self._resolve_audience(audience, resource_id, message))
        return self._deliver(ids, frame)

    def publish_room(self, room_id: str, message: ServerMessage,
                     payload: dict[str, object]) -> PublishReport:
        self._assert_owner()
        return self._publish_scoped(Audience.ROOM, room_id, message, payload)

    def publish_race(self, race_id: str, message: ServerMessage,
                     payload: dict[str, object]) -> PublishReport:
        self._assert_owner()
        return self._publish_scoped(Audience.RACE, race_id, message, payload)

    def publish_global(self, message: ServerMessage,
                       payload: dict[str, object]) -> PublishReport:
        """Broadcast ONLINE_UPDATE, GLOBAL_MESSAGE, ROOM_LIST_CHANGED, or SERVER_SHUTDOWN."""
        self._assert_owner()
        if type(message) is not ServerMessage:
            raise ValueError("Expected ServerMessage.")
        audience = EVENT_SCOPES.get(message)
        if audience in (Audience.PARTICIPANTS, Audience.LOBBY):
            return self._publish_scoped(audience, None, message, payload)
        self._validate_event(message, payload, Audience.ALL_CONNECTIONS)
        frame = encode_message(message, payload)
        ids = self._recipient_ids(tuple(c.connection_id for c in self._manager.snapshot()))
        return self._deliver(ids, frame)
