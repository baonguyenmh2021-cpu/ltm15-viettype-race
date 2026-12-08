
"""
LTM15 - VietType Race.

VTRP command and event definitions.
Author: Nguyen
"""

from enum import StrEnum
from typing import Final


# ==================================================
# 1. CLIENT -> SERVER (TCP)
# ==================================================

class ClientCommand(StrEnum):
    """Commands sent from the client to the server."""

    # Connection and authentication (C-01 - C-07)
    HELLO = "HELLO"
    REGISTER = "REGISTER"
    LOGIN = "LOGIN"
    GUEST = "GUEST"
    LOGOUT = "LOGOUT"
    QUIT = "QUIT"
    PONG = "PONG"

    # Player profile and lobby (C-08 - C-12)
    GET_PROFILE = "GET_PROFILE"
    UPDATE_PROFILE = "UPDATE_PROFILE"
    CHANGE_PASSWORD = "CHANGE_PASSWORD"
    LIST_ONLINE = "LIST_ONLINE"
    LIST_ROOMS = "LIST_ROOMS"

    # Room management (C-13 - C-20)
    CREATE = "CREATE"
    JOIN = "JOIN"
    LEAVE = "LEAVE"
    GET_ROOM = "GET_ROOM"
    SET_DIFFICULTY = "SET_DIFFICULTY"
    READY = "READY"
    UNREADY = "UNREADY"
    REPLAY = "REPLAY"

    # Multiplayer race (C-21 - C-23)
    PROGRESS = "PROGRESS"
    FINISH = "FINISH"
    GET_RESULT = "GET_RESULT"

    # Communication (C-24 - C-25, plus C-43 global chat)
    CHAT_ROOM = "CHAT_ROOM"
    CHAT_PRIVATE = "CHAT_PRIVATE"
    CHAT_GLOBAL = "CHAT_GLOBAL"

    # History and ranking (C-26 - C-30)
    GET_HISTORY = "GET_HISTORY"
    GET_RACE_DETAIL = "GET_RACE_DETAIL"
    GET_RECORDS = "GET_RECORDS"
    GET_LEADERBOARD = "GET_LEADERBOARD"
    GET_PERFORMANCE = "GET_PERFORMANCE"

    # Administration (C-31 - C-38)
    LIST_TEXTS = "LIST_TEXTS"
    GET_TEXT = "GET_TEXT"
    ADD_TEXT = "ADD_TEXT"
    UPDATE_TEXT = "UPDATE_TEXT"
    SET_TEXT_STATUS = "SET_TEXT_STATUS"
    GET_STATS = "GET_STATS"
    LIST_ACCOUNTS = "LIST_ACCOUNTS"
    SET_ACCOUNT_STATUS = "SET_ACCOUNT_STATUS"

    # Solo practice (C-39 - C-42)
    PRACTICE_START = "PRACTICE_START"
    PRACTICE_FINISH = "PRACTICE_FINISH"
    PRACTICE_CANCEL = "PRACTICE_CANCEL"
    GET_PRACTICE_HISTORY = "GET_PRACTICE_HISTORY"


# ==================================================
# 2. SERVER -> CLIENT (TCP)
# ==================================================

class ServerMessage(StrEnum):
    """Responses and events sent by the server."""

    # Responses (S-01 - S-02)
    OK = "OK"
    ERR = "ERR"

    # Connection and session events (S-03 - S-05)
    PING = "PING"
    SESSION_ENDED = "SESSION_ENDED"
    SERVER_SHUTDOWN = "SERVER_SHUTDOWN"

    # Lobby and room events (S-06 - S-09)
    ONLINE_UPDATE = "ONLINE_UPDATE"
    ROOM_LIST_CHANGED = "ROOM_LIST_CHANGED"
    ROOM_UPDATE = "ROOM_UPDATE"
    MEMBER_EVENT = "MEMBER_EVENT"

    # Race events (S-10 - S-16)
    TEXT = "TEXT"
    COUNTDOWN = "COUNTDOWN"
    GO = "GO"
    RACE = "RACE"
    RESULT = "RESULT"
    RACE_CANCELLED = "RACE_CANCELLED"
    SAVE_STATUS = "SAVE_STATUS"

    # Communication events (S-17 - S-18, plus S-23 global chat)
    CHAT_MESSAGE = "CHAT_MESSAGE"
    PRIVATE_MESSAGE = "PRIVATE_MESSAGE"
    GLOBAL_MESSAGE = "GLOBAL_MESSAGE"

    # Solo practice events (S-19 - S-22)
    PRACTICE_TEXT = "PRACTICE_TEXT"
    PRACTICE_COUNTDOWN = "PRACTICE_COUNTDOWN"
    PRACTICE_GO = "PRACTICE_GO"
    PRACTICE_TIMEOUT = "PRACTICE_TIMEOUT"


# ==================================================
# 3. UDP DISCOVERY
# ==================================================

class DiscoveryMessage(StrEnum):
    """UDP server discovery messages."""

    DISCOVER = "DISCOVER"
    HERE = "HERE"


# ==================================================
# 4. REQUEST AND RESPONSE CLASSIFICATION
# ==================================================

ONE_WAY_COMMANDS: Final[frozenset[ClientCommand]] = (
    frozenset({
        ClientCommand.PROGRESS,
        ClientCommand.PONG,
    })
)

REQUEST_COMMANDS: Final[frozenset[ClientCommand]] = (
    frozenset(ClientCommand) - ONE_WAY_COMMANDS
)

RESPONSE_MESSAGES: Final[frozenset[ServerMessage]] = (
    frozenset({
        ServerMessage.OK,
        ServerMessage.ERR,
    })
)

EVENT_MESSAGES: Final[frozenset[ServerMessage]] = (
    frozenset(ServerMessage) - RESPONSE_MESSAGES
)


# ==================================================
# 5. CLASSIFICATION HELPERS
# ==================================================

def requires_request_id(command: ClientCommand) -> bool:
    """Return whether a known command requires req_id."""
    return command in REQUEST_COMMANDS


def is_response(message: ServerMessage) -> bool:
    """Return whether a server message is a response."""
    return message in RESPONSE_MESSAGES


def is_event(message: ServerMessage) -> bool:
    """Return whether a server message is an event."""
    return message in EVENT_MESSAGES
