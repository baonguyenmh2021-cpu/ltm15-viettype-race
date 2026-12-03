
"""
LTM15 - VietType Race.

VTRP message encoder and decoder.
Author: Nguyen

References:
- VTRP Protocol Specification v1.0.
- BTN7, protocol.py: ENCODING, SEP and line framing.

Error code mapping remains provisional.
TCP stream buffering is implemented separately in N01.9.
"""

import json
import math
import re

from dataclasses import dataclass
from typing import Final

from common.commands import (
    ClientCommand,
    ServerMessage,
    DiscoveryMessage,
)

from common.constants import (
    ENCODING,
    COMMAND_SEPARATOR,
    FRAME_DELIMITER,
    MAX_TCP_FRAME_BYTES,
    MAX_UDP_DATAGRAM_BYTES,
)

from common.error_codes import (
    DraftErrorCode,
    ERROR_CODES_FINALIZED,
)


# ==================================================
# 1. PROTOCOL LIMITS
# ==================================================

# Provisional defensive limit for nested JSON.
MAX_JSON_DEPTH: Final[int] = 32


# ==================================================
# 2. PROTOCOL EXCEPTION
# ==================================================

class ProtocolError(ValueError):
    """Raised when a message violates the wire format."""

    def __init__(
        self,
        code: DraftErrorCode,
        message: str,
    ) -> None:
        self.code = code
        self.message = message

        super().__init__(message)


# ==================================================
# 3. DECODED MESSAGE
# ==================================================

@dataclass(frozen=True, slots=True)
class DecodedMessage:
    """Decoded protocol envelope."""

    command: (
        ClientCommand
        | ServerMessage
        | DiscoveryMessage
    )

    payload: dict[str, object]
    error_code: int | None = None


# ==================================================
# 4. STRICT JSON HELPERS
# ==================================================

def _reject_constant(value: str) -> None:
    """Reject NaN and Infinity."""

    raise ValueError("Non-finite JSON constant")


def _unique_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:

    result = {}

    for key, value in pairs:

        if key in result:
            raise ValueError("Duplicate JSON key")

        result[key] = value

    return result


def _check_json_value(
    value: object,
    depth: int = 0,
) -> None:
    """Check JSON types, Unicode and nesting depth."""

    if depth > MAX_JSON_DEPTH:
        raise ValueError("JSON nesting is too deep")

    if value is None or type(value) in (bool, int):
        return

    if isinstance(value, str):
        # Reject unpaired Unicode surrogates.
        value.encode(ENCODING, errors="strict")
        return

    if type(value) is float:

        if not math.isfinite(value):
            raise ValueError("Non-finite number")

        return

    if isinstance(value, list):

        for item in value:
            _check_json_value(item, depth + 1)

        return

    if isinstance(value, dict):

        for key, item in value.items():

            if not isinstance(key, str):
                raise ValueError("Invalid JSON key")

            key.encode(ENCODING, errors="strict")

            _check_json_value(item, depth + 1)

        return

    raise ValueError("Unsupported JSON value")


def _encode_json(payload: object) -> str:

    if not isinstance(payload, dict):
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Payload must be a JSON object.",
        )

    try:
        _check_json_value(payload)

        return json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )

    except (
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
    ):
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Cannot encode JSON payload.",
        ) from None


def _decode_json(text: str) -> dict[str, object]:

    try:
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )

        if not isinstance(payload, dict):
            raise ValueError(
                "Payload is not an object"
            )

        _check_json_value(payload)

        return payload

    except (
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
    ):
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Invalid JSON payload.",
        ) from None


# ==================================================
# 5. BYTE ENCODING AND DECODING
# ==================================================

def _encode_body(
    text: str,
    maximum: int,
) -> bytes:

    if "\n" in text or "\r" in text:
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Unexpected line delimiter.",
        )

    try:
        raw = text.encode(
            ENCODING,
            errors="strict",
        )

    except UnicodeEncodeError:
        raise ProtocolError(
            DraftErrorCode.INVALID_UTF8,
            "Invalid Unicode text.",
        ) from None

    if len(raw) > maximum:
        raise ProtocolError(
            DraftErrorCode.MESSAGE_TOO_LARGE,
            "Message exceeds byte limit.",
        )

    return raw


def _decode_body(
    raw: bytes,
    maximum: int,
) -> str:

    if not isinstance(raw, bytes):
        raise TypeError("Expected bytes")

    if len(raw) > maximum:
        raise ProtocolError(
            DraftErrorCode.MESSAGE_TOO_LARGE,
            "Message exceeds byte limit.",
        )

    if not raw or b"\n" in raw or b"\r" in raw:
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Expected one complete message body.",
        )

    try:
        return raw.decode(
            ENCODING,
            errors="strict",
        )

    except UnicodeDecodeError:
        raise ProtocolError(
            DraftErrorCode.INVALID_UTF8,
            "Invalid UTF-8 message.",
        ) from None


# ==================================================
# 6. TCP MESSAGE ENCODER
# ==================================================

def encode_message(
    command: ClientCommand | ServerMessage,
    payload: dict[str, object],
) -> bytes:
    """Encode one TCP message including the final LF."""

    if not isinstance(
        command,
        (ClientCommand, ServerMessage),
    ):
        raise ProtocolError(
            DraftErrorCode.UNKNOWN_COMMAND,
            "Invalid TCP command.",
        )

    if command is ServerMessage.ERR:
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Use encode_error for ERR.",
        )

    body = (
        command.value
        + COMMAND_SEPARATOR
        + _encode_json(payload)
    )

    raw = _encode_body(
        body,
        MAX_TCP_FRAME_BYTES,
    )

    return raw + FRAME_DELIMITER


# ==================================================
# 7. ERROR MESSAGE ENCODER
# ==================================================

def encode_error(
    code: DraftErrorCode,
    req_id: str | None,
    cmd: str | None,
    message: str,
    *,
    allow_draft: bool = False,
) -> bytes:
    """Encode ERR|code|JSON followed by LF."""

    if not isinstance(code, DraftErrorCode):
        raise TypeError("Expected DraftErrorCode")

    # Only error 3 is confirmed directly by LTM15.
    # Other numeric mappings require baseline review.
    if (
        not ERROR_CODES_FINALIZED
        and code is not DraftErrorCode.INVALID_STATE
        and not allow_draft
    ):
        raise RuntimeError(
            "Error code mapping is not finalized."
        )

    if req_id is not None and not isinstance(
        req_id, str
    ):
        raise TypeError("Invalid req_id")

    if cmd is not None and not isinstance(cmd, str):
        raise TypeError("Invalid command name")

    if not isinstance(message, str) or not message:
        raise ValueError("Error message is required")

    payload = {
        "req_id": req_id,
        "cmd": cmd,
        "message": message,
    }

    body = (
        f"ERR{COMMAND_SEPARATOR}"
        f"{int(code)}{COMMAND_SEPARATOR}"
        f"{_encode_json(payload)}"
    )

    return (
        _encode_body(body, MAX_TCP_FRAME_BYTES)
        + FRAME_DELIMITER
    )


# ==================================================
# 8. TCP MESSAGE DECODER
# ==================================================

def decode_message(
    raw: bytes,
    *,
    from_client: bool,
) -> DecodedMessage:
    """
    Decode one TCP frame body.

    The caller must remove LF before calling.
    This function does not read from a socket.
    """

    text = _decode_body(
        raw,
        MAX_TCP_FRAME_BYTES,
    )

    name, separator, content = text.partition(
        COMMAND_SEPARATOR
    )

    if not separator or not name:
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Missing command separator.",
        )

    message_type = (
        ClientCommand
        if from_client
        else ServerMessage
    )

    try:
        command = message_type(name)

    except ValueError:
        raise ProtocolError(
            DraftErrorCode.UNKNOWN_COMMAND,
            "Unknown or wrong-direction command.",
        ) from None

    error_code = None

    if command is ServerMessage.ERR:

        code_text, separator, content = (
            content.partition(COMMAND_SEPARATOR)
        )

        if (
            not separator
            or re.fullmatch(
                r"[1-9][0-9]{0,8}",
                code_text,
            ) is None
        ):
            raise ProtocolError(
                DraftErrorCode.INVALID_MESSAGE,
                "Invalid error code.",
            )

        # Preserve the numeric wire value.
        # Do not assume the draft mapping is final.
        error_code = int(code_text)

    payload = _decode_json(content)

    return DecodedMessage(
        command=command,
        payload=payload,
        error_code=error_code,
    )


# ==================================================
# 9. UDP DISCOVERY CODEC
# ==================================================

def encode_discovery(
    command: DiscoveryMessage,
    payload: dict[str, object],
) -> bytes:
    """Encode a UDP datagram without a final LF."""

    if not isinstance(command, DiscoveryMessage):
        raise ProtocolError(
            DraftErrorCode.UNKNOWN_COMMAND,
            "Invalid discovery command.",
        )

    body = (
        command.value
        + COMMAND_SEPARATOR
        + _encode_json(payload)
    )

    return _encode_body(
        body,
        MAX_UDP_DATAGRAM_BYTES,
    )


def decode_discovery(
    raw: bytes,
) -> DecodedMessage:
    """Decode one complete UDP discovery datagram."""

    text = _decode_body(
        raw,
        MAX_UDP_DATAGRAM_BYTES,
    )

    name, separator, content = text.partition(
        COMMAND_SEPARATOR
    )

    if not separator or not name:
        raise ProtocolError(
            DraftErrorCode.INVALID_MESSAGE,
            "Invalid discovery message.",
        )

    try:
        command = DiscoveryMessage(name)

    except ValueError:
        raise ProtocolError(
            DraftErrorCode.UNKNOWN_COMMAND,
            "Unknown discovery command.",
        ) from None

    return DecodedMessage(
        command=command,
        payload=_decode_json(content),
    )
