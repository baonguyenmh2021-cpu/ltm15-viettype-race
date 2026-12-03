
"""
LTM15 - VietType Race.

Draft VTRP error code definitions.
Reference: VTRP Protocol Specification v1.0, Section 4.
Author: Nguyen

The numeric mapping is provisional until the legacy
group assignment error codes have been audited.
"""

from enum import IntEnum, unique
from typing import Final


ERROR_CODES_FINALIZED: Final[bool] = False


@unique
class DraftErrorCode(IntEnum):
    """Provisional error codes for the VTRP protocol."""

    # ==================================================
    # 1. PROTOCOL AND NETWORK (001 - 010)
    # ==================================================

    INVALID_MESSAGE = 1
    UNKNOWN_COMMAND = 2
    INVALID_STATE = 3
    INVALID_ARGUMENT = 4
    MESSAGE_TOO_LARGE = 5
    INVALID_UTF8 = 6
    VERSION_MISMATCH = 7
    SERVER_FULL = 8
    INTERNAL_ERROR = 9
    FEATURE_DISABLED = 10

    # ==================================================
    # 2. AUTHENTICATION AND SESSION (101 - 108)
    # ==================================================

    UNAUTHENTICATED = 101
    FORBIDDEN = 102
    INVALID_CREDENTIALS = 103
    USERNAME_EXISTS = 104
    NICKNAME_EXISTS = 105
    ALREADY_LOGGED_IN = 106
    ACCOUNT_LOCKED = 107
    INVALID_PASSWORD = 108

    # ==================================================
    # 3. ROOM MANAGEMENT (201 - 210)
    # ==================================================

    ROOM_NOT_FOUND = 201
    ROOM_FULL = 202
    WRONG_ROOM_PASSWORD = 203
    ALREADY_IN_ROOM = 204
    NOT_IN_ROOM = 205
    NOT_ROOM_HOST = 206
    INVALID_CAPACITY = 207
    INVALID_DIFFICULTY = 208
    INSUFFICIENT_PLAYERS = 209
    NO_AVAILABLE_TEXT = 210

    # ==================================================
    # 4. RACE AND SCORING (301 - 309)
    # ==================================================

    RACE_NOT_FOUND = 301
    INVALID_RACE_ID = 302
    ALREADY_FINISHED = 303
    RACE_TIMEOUT = 304
    INVALID_PROGRESS = 305
    INVALID_FINISH_LENGTH = 306
    INVALID_DURATION = 307
    PARTICIPANT_DNF = 308
    RESULT_NOT_READY = 309

    # ==================================================
    # 5. CHAT (401 - 404)
    # ==================================================

    EMPTY_MESSAGE = 401
    CHAT_TOO_LONG = 402
    RECIPIENT_OFFLINE = 403
    CHAT_DISABLED = 404

    # ==================================================
    # 6. DATABASE AND RANKING (501 - 505)
    # ==================================================

    DATABASE_UNAVAILABLE = 501
    PERSISTENCE_FAILED = 502
    RESULT_NOT_FOUND = 503
    INVALID_DATE_RANGE = 504
    INVALID_PAGINATION = 505

    # ==================================================
    # 7. ADMINISTRATION (601 - 607)
    # ==================================================

    TEXT_NOT_FOUND = 601
    INVALID_TEXT_CONTENT = 602
    INVALID_TEXT_LENGTH = 603
    TEXT_VERSION_CONFLICT = 604
    FILE_STORAGE_ERROR = 605
    CHECKSUM_MISMATCH = 606
    ACCOUNT_NOT_FOUND = 607

    # ==================================================
    # 8. SOLO PRACTICE (701 - 705)
    # ==================================================

    PRACTICE_ALREADY_ACTIVE = 701
    PRACTICE_NOT_FOUND = 702
    INVALID_PRACTICE_ID = 703
    PRACTICE_TIMEOUT = 704
    PRACTICE_ALREADY_FINISHED = 705
