"""LTM15 - VietType Race: immutable application event models.

Author: Nguyen
N05.1: data contracts only. Admission owns sequence/timestamp and queueing.
No socket, thread, live exception, or mutable business object crosses this
boundary. Internal error codes are provisional and are not wire responses.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from ipaddress import IPv4Address
from math import isfinite
from types import MappingProxyType
from typing import Final

from common.commands import ClientCommand
from common.error_codes import DraftErrorCode
from common.protocol import DecodedMessage, ProtocolError
from common.validators import ValidationError, is_identifier, validate_client_payload


MAX_EVENT_JSON_DEPTH: Final[int] = 32

# JSON containers are copied recursively. MappingProxyType wraps only our
# private dictionaries; tuples replace arrays. Neither can be mutated.
type FrozenJSON = None | bool | int | float | str | tuple[FrozenJSON, ...] | Mapping[str, FrozenJSON]
type FrozenObject = Mapping[str, FrozenJSON]


def _text(value: object, name: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be non-empty text.")
    if any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF
           for char in value):
        raise ValueError(f"{name} contains invalid characters.")


def _identifier(value: object, name: str) -> None:
    if not is_identifier(value):
        raise ValueError(f"Invalid {name}.")


def _integer(value: object, name: str, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}.")


def _freeze(value: object, depth: int = 0) -> FrozenJSON:
    if depth > MAX_EVENT_JSON_DEPTH:
        raise ValueError("Event payload nesting is too deep.")
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        if not isfinite(value):
            raise ValueError("Event payload contains a non-finite number.")
        return value
    if type(value) is str:
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ValueError("Event payload contains invalid Unicode.")
        return value
    if type(value) in (dict, MappingProxyType):
        copied = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Event payload keys must be strings.")
            _freeze(key, depth + 1)
            copied[key] = _freeze(item, depth + 1)
        return MappingProxyType(copied)
    if type(value) in (list, tuple):
        return tuple(_freeze(item, depth + 1) for item in value)
    raise ValueError("Event payload must contain only JSON-compatible values.")


def _freeze_object(value: object) -> FrozenObject:
    if type(value) not in (dict, MappingProxyType):
        raise ValueError("Event payload must be a JSON object.")
    return _freeze(value)


def _thaw(value: FrozenJSON) -> object:
    """Return a detached mutable JSON tree for a consumer."""
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


class EventType(StrEnum):
    CONNECTED = "CONNECTED"
    COMMAND = "COMMAND"
    PROTOCOL_VIOLATION = "PROTOCOL_VIOLATION"
    DISCONNECT = "DISCONNECT"
    TIMER = "TIMER"
    WORKER_COMPLETED = "WORKER_COMPLETED"
    PERSISTENCE_COMPLETED = "PERSISTENCE_COMPLETED"
    SHUTDOWN = "SHUTDOWN"


# Proposed reserve classification, not a priority queue. N05.2 must keep
# admitted events in the same FIFO, even when reserve capacity is used.
CONTROL_EVENT_TYPES: Final[frozenset[EventType]] = frozenset(
    event_type for event_type in EventType if event_type is not EventType.COMMAND
)


@dataclass(frozen=True, slots=True)
class ConnectedPayload:
    host: str
    port: int

    def __post_init__(self) -> None:
        if type(self.host) is not str:
            raise ValueError("Peer host must be an IPv4 string.")
        object.__setattr__(self, "host", str(IPv4Address(self.host)))
        _integer(self.port, "peer port", 1)
        if self.port > 65535:
            raise ValueError("Peer port exceeds 65535.")


@dataclass(frozen=True, slots=True)
class CommandPayload:
    command: ClientCommand
    # Never include credentials, chat content or typed text in repr/logs.
    body: FrozenObject = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.command, ClientCommand):
            raise ValueError("Expected a ClientCommand.")
        snapshot = _freeze_object(self.body)
        validate_client_payload(self.command, _thaw(snapshot))
        object.__setattr__(self, "body", snapshot)

    @classmethod
    def from_message(cls, message: DecodedMessage) -> "CommandPayload":
        if not isinstance(message, DecodedMessage):
            raise ValueError("Expected DecodedMessage.")
        if message.error_code is not None:
            raise ValueError("Client commands cannot carry an error code.")
        return cls(message.command, message.payload)

    @property
    def request_id(self) -> str | None:
        return self.body.get("req_id")

    def to_message(self) -> DecodedMessage:
        """Create a fresh envelope; mutations cannot affect the event."""
        return DecodedMessage(self.command, _thaw(self.body))


@dataclass(frozen=True, slots=True)
class ProtocolViolationPayload:
    code: DraftErrorCode
    # The existing error callback does not provide reliable req_id/cmd.
    field_name: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.code, DraftErrorCode):
            raise ValueError("Expected a provisional DraftErrorCode.")
        if self.field_name is not None and type(self.field_name) is not str:
            raise ValueError("field_name must be text or None.")

    @classmethod
    def from_error(cls, error: ProtocolError | ValidationError) -> "ProtocolViolationPayload":
        if not isinstance(error, (ProtocolError, ValidationError)):
            raise ValueError("Expected a protocol or schema error.")
        name = error.field if isinstance(error, ValidationError) else None
        # Do not retain the exception, traceback, or untrusted raw message.
        return cls(error.code, name)


@dataclass(frozen=True, slots=True)
class DisconnectPayload:
    reason: str = field(repr=False)

    def __post_init__(self) -> None:
        _text(self.reason, "disconnect reason")


@dataclass(frozen=True, slots=True)
class TimerPayload:
    timer_id: str
    timer_kind: str
    target_id: str
    generation: int
    deadline_ns: int

    def __post_init__(self) -> None:
        for name in ("timer_id", "timer_kind", "target_id"):
            _identifier(getattr(self, name), name)
        _integer(self.generation, "timer generation")
        _integer(self.deadline_ns, "timer deadline")


@dataclass(frozen=True, slots=True)
class CompletionPayload:
    """Internal job result; operation-specific schemas come in N05.7/N06.

    session_generation is optional for pre-authentication or global jobs.
    A later coordinator must validate identity/generation before applying it.
    Result data is a detached JSON snapshot, not a DB cursor or domain object.
    """

    job_id: str
    operation: str
    succeeded: bool
    session_generation: int | None = None
    data: FrozenObject = field(default_factory=dict, repr=False)
    error_code: DraftErrorCode | None = None

    def __post_init__(self) -> None:
        _identifier(self.job_id, "job_id")
        _identifier(self.operation, "operation")
        if type(self.succeeded) is not bool:
            raise ValueError("succeeded must be bool.")
        if self.session_generation is not None:
            _integer(self.session_generation, "session generation")
        snapshot = _freeze_object(self.data)
        if self.succeeded:
            if self.error_code is not None:
                raise ValueError("Successful completion cannot carry an error code.")
        else:
            if not isinstance(self.error_code, DraftErrorCode):
                raise ValueError("Failed completion requires an internal error code.")
            if snapshot:
                raise ValueError("Failed completion cannot carry successful result data.")
        object.__setattr__(self, "data", snapshot)

    def copy_data(self) -> dict[str, object]:
        return _thaw(self.data)


@dataclass(frozen=True, slots=True)
class ShutdownPayload:
    reason: str = field(default="Server shutdown", repr=False)

    def __post_init__(self) -> None:
        _text(self.reason, "shutdown reason")


type EventPayload = (ConnectedPayload | CommandPayload | ProtocolViolationPayload |
                     DisconnectPayload | TimerPayload | CompletionPayload | ShutdownPayload)

_PAYLOAD_TYPES: Final = MappingProxyType({
    EventType.CONNECTED: ConnectedPayload,
    EventType.COMMAND: CommandPayload,
    EventType.PROTOCOL_VIOLATION: ProtocolViolationPayload,
    EventType.DISCONNECT: DisconnectPayload,
    EventType.TIMER: TimerPayload,
    EventType.WORKER_COMPLETED: CompletionPayload,
    EventType.PERSISTENCE_COMPLETED: CompletionPayload,
    EventType.SHUTDOWN: ShutdownPayload,
})

_CONNECTION_REQUIRED: Final = frozenset({
    EventType.CONNECTED, EventType.COMMAND,
    EventType.PROTOCOL_VIOLATION, EventType.DISCONNECT,
})


@dataclass(frozen=True, slots=True, kw_only=True)
class EventDraft:
    """A producer-created event, before admission assigns ordering."""

    event_type: EventType
    connection_id: str | None
    payload: EventPayload

    def __post_init__(self) -> None:
        if not isinstance(self.event_type, EventType):
            raise ValueError("Expected EventType.")
        if type(self.payload) is not _PAYLOAD_TYPES[self.event_type]:
            raise ValueError("Payload type does not match event type.")
        if self.connection_id is not None:
            _identifier(self.connection_id, "connection_id")
        elif self.event_type in _CONNECTION_REQUIRED:
            raise ValueError("This event requires a connection_id.")
        if self.event_type is EventType.SHUTDOWN and self.connection_id is not None:
            raise ValueError("Server shutdown is a global event.")
        if (isinstance(self.payload, CompletionPayload)
                and self.payload.session_generation is not None
                and self.connection_id is None):
            raise ValueError("Session-scoped completion requires connection_id.")

    @property
    def is_control(self) -> bool:
        return self.event_type in CONTROL_EVENT_TYPES

    @classmethod
    def from_command(cls, connection_id: str, message: DecodedMessage) -> "EventDraft":
        return cls(event_type=EventType.COMMAND, connection_id=connection_id,
                   payload=CommandPayload.from_message(message))

    @classmethod
    def from_protocol_error(cls, connection_id: str,
                            error: ProtocolError | ValidationError) -> "EventDraft":
        return cls(event_type=EventType.PROTOCOL_VIOLATION, connection_id=connection_id,
                   payload=ProtocolViolationPayload.from_error(error))


@dataclass(frozen=True, slots=True, kw_only=True)
class ApplicationEvent(EventDraft):
    """An event stamped by admission; no timestamp is generated here."""

    sequence: int
    received_at_ns: int

    def __post_init__(self) -> None:
        # Explicit base call works with slotted dataclasses on Python 3.12.
        EventDraft.__post_init__(self)
        _integer(self.sequence, "sequence", 1)
        _integer(self.received_at_ns, "received_at_ns")
        if (isinstance(self.payload, TimerPayload)
                and self.received_at_ns < self.payload.deadline_ns):
            raise ValueError("Timer cannot be admitted before its deadline.")

    @classmethod
    def from_draft(cls, draft: EventDraft, *, sequence: int,
                   received_at_ns: int) -> "ApplicationEvent":
        if type(draft) is not EventDraft:
            raise ValueError("Expected an unstamped EventDraft.")
        return cls(event_type=draft.event_type, connection_id=draft.connection_id,
                   payload=draft.payload, sequence=sequence, received_at_ns=received_at_ns)
