"""LTM15 - VietType Race TCP and UDP server entry point."""

import logging
from collections.abc import Sequence

from common.commands import ServerMessage
from common.constants import PROTOCOL_VERSION
from common.protocol import DecodedMessage, ProtocolError, encode_message
from common.validators import ValidationError
from server.config import parse_server_args
from server.network.connection import Connection, EnqueueResult
from server.runtime import DIAGNOSTIC_MODE, ServerRuntime, diagnostic_rejection, hello_data

LOGGER = logging.getLogger(__name__)


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def handle_message(connection: Connection, message: DecodedMessage) -> None:
    """Diagnostic callback retained for callers using TCPServer directly."""
    LOGGER.info("Received: id=%s, command=%s",
                connection.connection_id, message.command.value)
    reason = diagnostic_rejection(message.command, message.payload.get("version"))
    if reason is not None:
        connection.close(reason)
        return
    response = encode_message(ServerMessage.OK, {
        "req_id": message.payload["req_id"],
        "cmd": message.command.value,
        "data": hello_data(),
    })
    if connection.enqueue(response) is EnqueueResult.FULL:
        connection.close("Send queue full")


def handle_error(connection: Connection, error: ProtocolError | ValidationError) -> None:
    """Diagnostic error callback for a standalone TCPServer."""
    LOGGER.warning("Protocol violation: id=%s, error=%s",
                   connection.connection_id, error.code.name)
    connection.close("Invalid protocol message")


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_server_args(argv)
    configure_logging()
    LOGGER.info("LTM15 - VietType Race")
    LOGGER.info("Protocol version: %s", PROTOCOL_VERSION)
    LOGGER.info("Mode: %s", "Session commands enabled" if config.sessions_enabled else DIAGNOSTIC_MODE)
    if config.postgres_accounts:
        LOGGER.info("Account and race persistence: PostgreSQL")
    elif config.sqlite_path is not None:
        LOGGER.info("Account and race persistence: SQLite (%s)", config.sqlite_path)
    else:
        LOGGER.info("Account and race persistence: DISABLED (memory-only)")
    LOGGER.info("Host=%s, Port=%d, Max clients=%d",
                config.host, config.port, config.max_clients)
    if config.udp_port is None:
        LOGGER.info("UDP discovery: DISABLED")
    else:
        LOGGER.info("UDP discovery: ENABLED")
        LOGGER.info("UDP port=%d, Server name=%s", config.udp_port, config.server_name)
        LOGGER.info("Simulated UDP loss: %.1f%%", config.loss * 100)

    try:
        return 0 if ServerRuntime(config).run() else 1
    except Exception:
        LOGGER.exception("Unexpected server failure")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
