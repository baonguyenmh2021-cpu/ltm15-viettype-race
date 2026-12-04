
"""
LTM15 - VietType Race.

TCP server entry point.
Author: Nguyen

Temporary network diagnostic mode.
Business services will be integrated in N05 and N06.
"""

import logging

from collections.abc import Sequence

from common.commands import (
    ClientCommand,
    ServerMessage,
)

from common.constants import (
    PROTOCOL_VERSION,
)

from common.protocol import (
    DecodedMessage,
    ProtocolError,
    encode_message,
)

from common.validators import ValidationError

from server.config import parse_server_args

from server.network.connection import (
    Connection,
    EnqueueResult,
)

from server.network.tcp_server import TCPServer

LOGGER = logging.getLogger(__name__)

# ==================================================
# 1. LOGGING
# ==================================================

def configure_logging() -> None:
    """Configure console logging."""

    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s "
            "[%(levelname)s] "
            "[%(threadName)s] "
            "%(message)s"
        ),
        datefmt="%Y-%m-%d %H:%M:%S",
    )

# ==================================================
# 2. TEMPORARY MESSAGE HANDLER
# ==================================================

def handle_message(
    connection: Connection,
    message: DecodedMessage,
) -> None:
    """Handle diagnostic HELLO requests only."""

    LOGGER.info(
        "Received: id=%s, command=%s",
        connection.connection_id,
        message.command.value,
    )

    # Do not simulate successful business operations.
    if message.command != ClientCommand.HELLO:

        connection.close(
            "Business services not available"
        )

        return

    if message.payload["version"] != PROTOCOL_VERSION:

        connection.close(
            "Protocol version mismatch"
        )

        return

    response = encode_message(
        ServerMessage.OK,
        {
            "req_id": message.payload["req_id"],
            "cmd": ClientCommand.HELLO.value,
            "data": {
                "version": PROTOCOL_VERSION,
                "mode": "NETWORK_SMOKE_TEST",
            },
        },
    )

    result = connection.enqueue(response)

    if result is EnqueueResult.FULL:

        connection.close(
            "Send queue full"
        )

# ==================================================
# 3. TEMPORARY ERROR HANDLER
# ==================================================

def handle_error(
    connection: Connection,
    error: ProtocolError | ValidationError,
) -> None:
    """Log invalid protocol input safely."""

    LOGGER.warning(
        "Protocol violation: id=%s, error=%s",
        connection.connection_id,
        error.code.name,
    )

    # Diagnostic policy only.
    # Final ERR mapping will be integrated later.
    connection.close(
        "Invalid protocol message"
    )

# ==================================================
# 4. APPLICATION ENTRY POINT
# ==================================================

def main(
    argv: Sequence[str] | None = None,
) -> int:
    """Start the TCP server."""

    config = parse_server_args(argv)

    configure_logging()

    LOGGER.info(
        "LTM15 - VietType Race"
    )

    LOGGER.info(
        "Protocol version: %s",
        PROTOCOL_VERSION,
    )

    LOGGER.info(
        "Mode: NETWORK_SMOKE_TEST"
    )

    LOGGER.info(
        "Host=%s, Port=%d, Max clients=%d",
        config.host,
        config.port,
        config.max_clients,
    )

    server = TCPServer(
        config=config,
        on_message=handle_message,
        on_error=handle_error,
    )

    try:

        server.serve_forever()

    except KeyboardInterrupt:

        LOGGER.info(
            "Shutdown requested by user"
        )

        return 0

    except OSError:

        LOGGER.exception(
            "TCP server socket error"
        )

        return 1

    except Exception:

        LOGGER.exception(
            "Unexpected server failure"
        )

        return 1

    return 0

if __name__ == "__main__":
    raise SystemExit(main())