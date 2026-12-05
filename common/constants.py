
"""
LTM15 - VietType Race.

Shared protocol and business constants.
Author: Nguyen
"""

from typing import Final


# ==================================================
# 1. PROTOCOL CONFIGURATION
# ==================================================

PROTOCOL_NAME: Final[str] = "VTRP"
PROTOCOL_VERSION: Final[str] = "1.0"

ENCODING: Final[str] = "utf-8"
COMMAND_SEPARATOR: Final[str] = "|"
FRAME_DELIMITER: Final[bytes] = b"\n"


# ==================================================
# 2. NETWORK LIMITS
# ==================================================

MAX_TCP_FRAME_BYTES: Final[int] = 16_384
MAX_UDP_DATAGRAM_BYTES: Final[int] = 1_024

DEFAULT_SERVER_HOST: Final[str] = "0.0.0.0"
DEFAULT_CLIENT_HOST: Final[str] = "127.0.0.1"

TCP_PORT_BASE: Final[int] = 9000
UDP_PORT_BASE: Final[int] = 8000

DEFAULT_MAX_CLIENTS: Final[int] = 50


# ==================================================
# 3. UDP DISCOVERY
# ==================================================

DISCOVERY_TIMEOUT_SECONDS: Final[float] = 2.0
DISCOVERY_MAX_RETRIES: Final[int] = 3

DISCOVERY_MAX_ATTEMPTS: Final[int] = (
    DISCOVERY_MAX_RETRIES + 1
)


# ==================================================
# 4. HEARTBEAT
# ==================================================

HEARTBEAT_INTERVAL_SECONDS: Final[float] = 10.0
HEARTBEAT_TIMEOUT_SECONDS: Final[float] = 30.0


# ==================================================
# 5. ROOM AND RACE
# ==================================================

MIN_ROOM_PLAYERS: Final[int] = 2
MAX_ROOM_PLAYERS: Final[int] = 8

READY_TIMEOUT_SECONDS: Final[int] = 30
COUNTDOWN_SECONDS: Final[int] = 3
RACE_TIMEOUT_SECONDS: Final[int] = 180


# ==================================================
# 6. REAL-TIME SYNCHRONIZATION
# ==================================================

MAX_PROGRESS_PER_SECOND: Final[int] = 5

PROGRESS_MIN_INTERVAL_SECONDS: Final[float] = (
    1.0 / MAX_PROGRESS_PER_SECOND
)

RACE_SNAPSHOT_INTERVAL_SECONDS: Final[float] = 0.2


# ==================================================
# 7. SCORING
# ==================================================

CHARS_PER_WORD: Final[int] = 5
SECONDS_PER_MINUTE: Final[int] = 60

MIN_RANKING_ACCURACY_PERCENT: Final[int] = 80


# ==================================================
# 8. TEXT DIFFICULTY
# ==================================================

EASY_MIN_CHARS: Final[int] = 50
EASY_MAX_CHARS: Final[int] = 100

MEDIUM_MIN_CHARS: Final[int] = 101
MEDIUM_MAX_CHARS: Final[int] = 250

HARD_MIN_CHARS: Final[int] = 251
HARD_MAX_CHARS: Final[int] = 500

UNICODE_NORMALIZATION_FORM: Final[str] = "NFC"


# ==================================================
# 9. INPUT LIMITS
# ==================================================

MAX_USERNAME_LENGTH: Final[int] = 24
MAX_ROOM_NAME_LENGTH: Final[int] = 50
MAX_CHAT_LENGTH: Final[int] = 500


# ==================================================
# 10. QUEUE AND TIMEOUT DEFAULTS
# ==================================================

DEFAULT_SEND_QUEUE_CAPACITY: Final[int] = 100

DEFAULT_CONNECT_TIMEOUT_SECONDS: Final[float] = 5.0
DEFAULT_HELLO_TIMEOUT_SECONDS: Final[float] = 5.0
DEFAULT_AUTH_TIMEOUT_SECONDS: Final[float] = 60.0
DEFAULT_SEND_TIMEOUT_SECONDS: Final[float] = 5.0
DEFAULT_SHUTDOWN_TIMEOUT_SECONDS: Final[float] = 10.0
