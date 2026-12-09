
"""
LTM15 - VietType Race.

Shared input validators and request schemas.
Reference: VTRP Protocol Specification v1.0.
Author: Nguyen

Additional schema limits are provisional.
This module does not perform authentication, authorization,
database access or business state validation.
"""

import re
import unicodedata

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Final

from common.commands import (
    ClientCommand,
    DiscoveryMessage,
)
from common.constants import (
    MAX_USERNAME_LENGTH,
    MAX_ROOM_NAME_LENGTH,
    MAX_CHAT_LENGTH,
    MIN_ROOM_PLAYERS,
    MAX_ROOM_PLAYERS,
    HARD_MAX_CHARS,
)
from common.enums import Difficulty, RoomType
from common.error_codes import DraftErrorCode


# ==================================================
# 1. PROVISIONAL SCHEMA LIMITS
# ==================================================

MAX_ID_LENGTH: Final[int] = 64
MAX_PASSWORD_LENGTH: Final[int] = 128
MAX_NICKNAME_LENGTH: Final[int] = 24
MAX_DISPLAY_NAME_LENGTH: Final[int] = 50
MAX_TITLE_LENGTH: Final[int] = 100
MAX_PAGE_SIZE: Final[int] = 20
DEFAULT_PAGE_SIZE: Final[int] = 20
MAX_SERVER_NAME_LENGTH: Final[int] = 100


# ==================================================
# 2. VALIDATION EXCEPTION
# ==================================================

class ValidationError(ValueError):
    """Raised when a payload violates its schema."""

    def __init__(
        self,
        code: DraftErrorCode,
        message: str,
        field: str | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.field = field

        super().__init__(message)


# ==================================================
# 3. FIELD RULE
# ==================================================

@dataclass(frozen=True, slots=True)
class FieldRule:
    """Validation rule for one payload field."""

    check: Callable[[object], bool]
    code: DraftErrorCode = (
        DraftErrorCode.INVALID_ARGUMENT
    )


@dataclass(frozen=True, slots=True)
class Schema:
    """Required and optional payload fields."""

    required: tuple[tuple[str, FieldRule], ...]
    optional: tuple[tuple[str, FieldRule], ...] = ()


# ==================================================
# 4. BASIC VALIDATORS
# ==================================================

def is_integer(value: object) -> bool:
    """Reject bool even though bool subclasses int."""
    return type(value) is int


def integer_range(
    minimum: int,
    maximum: int | None = None,
) -> Callable[[object], bool]:

    def check(value: object) -> bool:
        if not is_integer(value):
            return False

        return (
            value >= minimum
            and (
                maximum is None
                or value <= maximum
            )
        )

    return check


def is_unicode_string(value: object) -> bool:
    """Reject non-string values and lone surrogates."""
    return isinstance(value, str) and not any(
        unicodedata.category(char) == "Cs"
        for char in value
    )


def text_rule(
    maximum: int,
    *,
    allow_empty: bool = False,
) -> Callable[[object], bool]:

    def check(value: object) -> bool:
        if not is_unicode_string(value):
            return False

        if not allow_empty and not value.strip():
            return False

        return (
            len(value) <= maximum
            and not any(
                unicodedata.category(char) in {
                    "Cc", "Zl", "Zp"
                }
                for char in value
            )
        )

    return check


def is_identifier(value: object) -> bool:
    """Validate a protocol identifier."""

    if not is_unicode_string(value):
        return False

    if not 1 <= len(value) <= MAX_ID_LENGTH:
        return False

    return not any(
        char == "|"
        or char.isspace()
        or unicodedata.category(char) in {
            "Cc", "Cf", "Cs"
        }
        for char in value
    )


def canonical_name(value: str) -> str:
    """Use one key for comparing usernames and Guest nicknames."""
    decomposed = unicodedata.normalize("NFD", value.strip())
    return unicodedata.normalize("NFC", decomposed.casefold().lower())


def is_password(value: object) -> bool:
    """Validate transport limits without trimming."""

    return (
        is_unicode_string(value)
        and 1 <= len(value) <= MAX_PASSWORD_LENGTH
        and not any(
            unicodedata.category(char) == "Cc"
            for char in value
        )
    )


def one_of(
    *allowed: str,
) -> Callable[[object], bool]:

    values = frozenset(allowed)

    def check(value: object) -> bool:
        return isinstance(value, str) and value in values

    return check


def is_iso_date(value: object) -> bool:
    """Validate an ISO date in YYYY-MM-DD format."""

    if not isinstance(value, str):
        return False

    if re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
        value,
    ) is None:
        return False

    try:
        date.fromisoformat(value)
    except ValueError:
        return False

    return True


# ==================================================
# 5. REUSABLE FIELD RULES
# ==================================================

IDENTIFIER = FieldRule(is_identifier)

USERNAME = FieldRule(
    lambda value: (
        text_rule(MAX_USERNAME_LENGTH)(value)
        and "|" not in value
    )
)

PASSWORD = FieldRule(is_password)

NICKNAME = FieldRule(
    lambda value: (
        text_rule(MAX_NICKNAME_LENGTH)(value)
        and "|" not in value
    )
)

DISPLAY_NAME = FieldRule(
    text_rule(MAX_DISPLAY_NAME_LENGTH)
)

ROOM_NAME = FieldRule(
    text_rule(MAX_ROOM_NAME_LENGTH)
)

CAPACITY = FieldRule(
    integer_range(
        MIN_ROOM_PLAYERS,
        MAX_ROOM_PLAYERS,
    ),
    DraftErrorCode.INVALID_CAPACITY,
)

DIFFICULTY = FieldRule(
    one_of(*(item.value for item in Difficulty)),
    DraftErrorCode.INVALID_DIFFICULTY,
)

ROOM_TYPE = FieldRule(
    one_of(*(item.value for item in RoomType))
)

CORRECT_CHARS = FieldRule(
    integer_range(0, HARD_MAX_CHARS),
    DraftErrorCode.INVALID_PROGRESS,
)

CHAT_CONTENT = FieldRule(
    text_rule(MAX_CHAT_LENGTH)
)

# FINISH content is validated against the actual
# target text by the race or practice service.
TYPED_CONTENT = FieldRule(is_unicode_string)

TEXT_CONTENT = FieldRule(
    lambda value: (
        is_unicode_string(value)
        and bool(value.strip())
        and not any(
            unicodedata.category(char) in {
                "Cc", "Zl", "Zp"
            }
            for char in value
        )
    ),
    DraftErrorCode.INVALID_TEXT_CONTENT,
)

PAGE = FieldRule(
    integer_range(1),
    DraftErrorCode.INVALID_PAGINATION,
)

PAGE_SIZE = FieldRule(
    integer_range(1, MAX_PAGE_SIZE),
    DraftErrorCode.INVALID_PAGINATION,
)

VERSION_NUMBER = FieldRule(integer_range(1))

PLAYER_ID = FieldRule(integer_range(1))

DATE_FIELD = FieldRule(
    is_iso_date,
    DraftErrorCode.INVALID_DATE_RANGE,
)

TITLE = FieldRule(
    text_rule(MAX_TITLE_LENGTH)
)

RESULT_STATUS = FieldRule(
    one_of("COMPLETED", "DNF")
)

TEXT_STATUS = FieldRule(
    one_of("ACTIVE", "INACTIVE")
)

ACCOUNT_STATUS = FieldRule(
    one_of("ACTIVE", "LOCKED")
)

STATS_SECTION = FieldRule(
    one_of("BUSINESS", "NETWORK", "ALL")
)

BOOLEAN = FieldRule(lambda value: type(value) is bool)


# ==================================================
# 6. SCHEMA CONSTRUCTION
# ==================================================

def request_schema(
    required: dict[str, FieldRule] | None = None,
    optional: dict[str, FieldRule] | None = None,
    *,
    request_id: bool = True,
) -> Schema:

    fields = {}

    if request_id:
        fields["req_id"] = IDENTIFIER

    fields.update(required or {})

    optional_fields = optional or {}

    if fields.keys() & optional_fields.keys():
        raise ValueError("Duplicate schema field")

    return Schema(
        required=tuple(fields.items()),
        optional=tuple(optional_fields.items()),
    )


def paginated_schema(
    required: dict[str, FieldRule] | None = None,
    optional: dict[str, FieldRule] | None = None,
) -> Schema:

    return request_schema(
        required={
            "page": PAGE,
            **(required or {}),
        },
        optional={
            "page_size": PAGE_SIZE,
            **(optional or {}),
        },
    )


# ==================================================
# 7. CLIENT REQUEST SCHEMAS (C-01 TO C-42)
# ==================================================

_CLIENT_SCHEMAS: Final[dict[ClientCommand, Schema]] = {

    # Connection and authentication
    ClientCommand.HELLO: request_schema({
        "version": IDENTIFIER,
    }),

    ClientCommand.REGISTER: request_schema({
        "username": USERNAME,
        "password": PASSWORD,
        "display_name": DISPLAY_NAME,
    }),

    ClientCommand.LOGIN: request_schema({
        "username": USERNAME,
        "password": PASSWORD,
    }),

    ClientCommand.GUEST: request_schema({
        "nickname": NICKNAME,
    }),

    ClientCommand.LOGOUT: request_schema(),

    ClientCommand.QUIT: request_schema(),

    ClientCommand.PONG: request_schema(
        {"ping_id": IDENTIFIER},
        request_id=False,
    ),

    # Profile and lobby
    ClientCommand.GET_PROFILE: request_schema(),

    ClientCommand.UPDATE_PROFILE: request_schema({
        "display_name": DISPLAY_NAME,
    }),

    ClientCommand.CHANGE_PASSWORD: request_schema({
        "current_password": PASSWORD,
        "new_password": PASSWORD,
    }),

    ClientCommand.LIST_ONLINE: request_schema(),

    ClientCommand.LIST_ROOMS: paginated_schema(
        optional={
            "search": FieldRule(
                text_rule(
                    MAX_ROOM_NAME_LENGTH,
                    allow_empty=True,
                )
            ),
            "difficulty": DIFFICULTY,
        }
    ),

    # Room management
    ClientCommand.CREATE: request_schema(
        required={
            "room_name": ROOM_NAME,
            "capacity": CAPACITY,
            "room_type": ROOM_TYPE,
            "difficulty": DIFFICULTY,
        },
        optional={"password": PASSWORD},
    ),

    ClientCommand.JOIN: request_schema(
        required={"room_id": IDENTIFIER},
        optional={"password": PASSWORD},
    ),

    ClientCommand.LEAVE: request_schema({
        "room_id": IDENTIFIER,
    }),

    ClientCommand.GET_ROOM: request_schema({
        "room_id": IDENTIFIER,
    }),

    ClientCommand.SET_DIFFICULTY: request_schema({
        "room_id": IDENTIFIER,
        "difficulty": DIFFICULTY,
    }),

    ClientCommand.READY: request_schema({
        "room_id": IDENTIFIER,
    }),

    ClientCommand.UNREADY: request_schema({
        "room_id": IDENTIFIER,
    }),

    ClientCommand.REPLAY: request_schema({
        "room_id": IDENTIFIER,
    }),

    # Multiplayer race
    ClientCommand.PROGRESS: request_schema(
        required={
            "race_id": IDENTIFIER,
            "correct_chars": CORRECT_CHARS,
        },
        request_id=False,
    ),

    ClientCommand.FINISH: request_schema({
        "race_id": IDENTIFIER,
        "content": TYPED_CONTENT,
    }),

    ClientCommand.GET_RESULT: request_schema({
        "race_id": IDENTIFIER,
    }),

    # Communication
    ClientCommand.CHAT_ROOM: request_schema({
        "room_id": IDENTIFIER,
        "content": CHAT_CONTENT,
    }),

    ClientCommand.CHAT_PRIVATE: request_schema({
        "recipient_id": IDENTIFIER,
        "content": CHAT_CONTENT,
    }),

    ClientCommand.CHAT_GLOBAL: request_schema({
        "content": CHAT_CONTENT,
    }),

    # History and ranking
    ClientCommand.GET_HISTORY: paginated_schema(
        optional={"status": RESULT_STATUS}
    ),

    ClientCommand.GET_RACE_DETAIL: request_schema({
        "race_id": IDENTIFIER,
    }),

    ClientCommand.GET_RECORDS: request_schema(
        optional={"difficulty": DIFFICULTY}
    ),

    ClientCommand.GET_LEADERBOARD: paginated_schema(
        required={"week_start": DATE_FIELD}
    ),

    ClientCommand.GET_PERFORMANCE: request_schema({
        "from_date": DATE_FIELD,
        "to_date": DATE_FIELD,
    }),

    # Administration
    ClientCommand.LIST_TEXTS: paginated_schema(
        optional={
            "difficulty": DIFFICULTY,
            "status": TEXT_STATUS,
        }
    ),

    ClientCommand.GET_TEXT: request_schema({
        "text_id": IDENTIFIER,
        "version": VERSION_NUMBER,
    }),

    ClientCommand.ADD_TEXT: request_schema({
        "title": TITLE,
        "content": TEXT_CONTENT,
        "difficulty": DIFFICULTY,
    }),

    ClientCommand.UPDATE_TEXT: request_schema({
        "text_id": IDENTIFIER,
        "expected_version": VERSION_NUMBER,
        "title": TITLE,
        "content": TEXT_CONTENT,
        "difficulty": DIFFICULTY,
    }),

    ClientCommand.SET_TEXT_STATUS: request_schema({
        "text_id": IDENTIFIER,
        "status": TEXT_STATUS,
    }),

    ClientCommand.GET_STATS: request_schema({
        "section": STATS_SECTION,
    }),

    ClientCommand.LIST_ACCOUNTS: paginated_schema(),

    ClientCommand.SET_ACCOUNT_STATUS: request_schema({
        "player_id": PLAYER_ID,
        "status": ACCOUNT_STATUS,
    }),

    # Solo practice
    ClientCommand.PRACTICE_START: request_schema(
        {"difficulty": DIFFICULTY},
        optional={"with_ghost": BOOLEAN},
    ),

    ClientCommand.PRACTICE_FINISH: request_schema({
        "practice_id": IDENTIFIER,
        "content": TYPED_CONTENT,
    }),

    ClientCommand.PRACTICE_CANCEL: request_schema({
        "practice_id": IDENTIFIER,
    }),

    ClientCommand.GET_PRACTICE_HISTORY: (
        paginated_schema()
    ),
}


# ==================================================
# 8. UDP DISCOVERY SCHEMAS
# ==================================================

_DISCOVERY_SCHEMAS: Final[
    dict[DiscoveryMessage, Schema]
] = {

    DiscoveryMessage.DISCOVER: request_schema(
        required={
            "protocol": IDENTIFIER,
            "version": IDENTIFIER,
            "nonce": IDENTIFIER,
        },
        request_id=False,
    ),

    DiscoveryMessage.HERE: request_schema(
        required={
            "protocol": IDENTIFIER,
            "version": IDENTIFIER,
            "nonce": IDENTIFIER,
            "server_name": FieldRule(
                text_rule(MAX_SERVER_NAME_LENGTH)
            ),
            "tcp_port": FieldRule(
                integer_range(1, 65535)
            ),
        },
        request_id=False,
    ),
}


# ==================================================
# 9. GENERIC SCHEMA VALIDATION
# ==================================================

def validate_schema(
    payload: object,
    schema: Schema,
) -> None:

    if not isinstance(payload, dict):
        raise ValidationError(
            DraftErrorCode.INVALID_MESSAGE,
            "Payload must be a JSON object.",
        )

    required = dict(schema.required)
    optional = dict(schema.optional)

    # Reject missing required fields.
    for field in required:
        if field not in payload:
            raise ValidationError(
                DraftErrorCode.INVALID_ARGUMENT,
                "Required field is missing.",
                field,
            )

    # Reject unknown fields.
    allowed = required.keys() | optional.keys()

    if any(key not in allowed for key in payload):
        raise ValidationError(
            DraftErrorCode.INVALID_ARGUMENT,
            "Unexpected payload field.",
        )

    # Validate field types and values.
    for field, rule in (
        schema.required + schema.optional
    ):
        if field in payload:
            if not rule.check(payload[field]):
                raise ValidationError(
                    rule.code,
                    "Invalid field value.",
                    field,
                )


# ==================================================
# 10. PUBLIC VALIDATION FUNCTIONS
# ==================================================

def validate_client_payload(
    command: ClientCommand | str,
    payload: object,
) -> None:

    try:
        command = ClientCommand(command)
    except (TypeError, ValueError):
        raise ValidationError(
            DraftErrorCode.UNKNOWN_COMMAND,
            "Unknown client command.",
        ) from None

    schema = _CLIENT_SCHEMAS[command]

    validate_schema(payload, schema)

    # Schema validation above guarantees a dict.
    if command == ClientCommand.CREATE:

        if payload["room_type"] == RoomType.PRIVATE:
            if "password" not in payload:
                raise ValidationError(
                    DraftErrorCode.INVALID_ARGUMENT,
                    "Private room requires a password.",
                    "password",
                )

        elif "password" in payload:
            raise ValidationError(
                DraftErrorCode.INVALID_ARGUMENT,
                "Public room must not have a password.",
                "password",
            )

    if command == ClientCommand.GET_PERFORMANCE:

        if payload["from_date"] > payload["to_date"]:
            raise ValidationError(
                DraftErrorCode.INVALID_DATE_RANGE,
                "Invalid date range.",
                "to_date",
            )


def validate_discovery_payload(
    message: DiscoveryMessage | str,
    payload: object,
) -> None:

    try:
        message = DiscoveryMessage(message)
    except (TypeError, ValueError):
        raise ValidationError(
            DraftErrorCode.UNKNOWN_COMMAND,
            "Unknown discovery message.",
        ) from None

    validate_schema(
        payload,
        _DISCOVERY_SCHEMAS[message],
    )


# ==================================================
# 11. SCHEMA COMPLETENESS CHECK
# ==================================================

if set(_CLIENT_SCHEMAS) != set(ClientCommand):
    raise RuntimeError("Incomplete client schemas")

if set(_DISCOVERY_SCHEMAS) != set(DiscoveryMessage):
    raise RuntimeError("Incomplete discovery schemas")
