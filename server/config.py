
"""
LTM15 - VietType Race.

TCP and UDP server configuration.
Author: Nguyen
"""

import argparse

from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address

from common.commands import DiscoveryMessage

from common.constants import (
    DEFAULT_SERVER_HOST,
    DEFAULT_MAX_CLIENTS,
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
)

from common.validators import (
    ValidationError,
    validate_discovery_payload,
)


# ==================================================
# 1. SERVER CONFIGURATION MODEL
# ==================================================

DEFAULT_SQLITE_DB_PATH = "data/db/viettype.db"


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """Immutable network server configuration."""

    host: str
    port: int
    max_clients: int

    udp_port: int | None = None
    server_name: str = "VietType Race"
    loss: float = 0.0
    enable_guest: bool = False
    postgres_accounts: bool = False
    sqlite_path: str | None = None

    @property
    def sessions_enabled(self) -> bool:
        return self.enable_guest or self.postgres_accounts or (self.sqlite_path is not None)

    @property
    def discovery_enabled(self) -> bool:
        """Return whether UDP discovery is enabled."""

        return self.udp_port is not None


# ==================================================
# 2. ARGUMENT VALIDATORS
# ==================================================

def ipv4_address(value: str) -> str:
    """Validate an IPv4 bind address."""

    try:
        return str(IPv4Address(value))

    except ValueError:

        raise argparse.ArgumentTypeError(
            "Host must be a valid IPv4 address."
        ) from None


def valid_port(value: str) -> int:
    """Validate a TCP or UDP port number."""

    try:

        port = int(value)

    except ValueError:

        raise argparse.ArgumentTypeError(
            "Port must be an integer."
        ) from None

    if not 1 <= port <= 65535:

        raise argparse.ArgumentTypeError(
            "Port must be between 1 and 65535."
        )

    return port


def positive_integer(value: str) -> int:
    """Validate a positive integer."""

    try:

        number = int(value)

    except ValueError:

        raise argparse.ArgumentTypeError(
            "Value must be an integer."
        ) from None

    if number < 1:

        raise argparse.ArgumentTypeError(
            "Value must be greater than zero."
        )

    return number


def valid_server_name(value: str) -> str:
    """Validate the advertised discovery server name."""

    payload = {
        "protocol": PROTOCOL_NAME,
        "version": PROTOCOL_VERSION,
        "nonce": "validation",
        "server_name": value,
        "tcp_port": 1,
    }

    try:

        validate_discovery_payload(
            DiscoveryMessage.HERE,
            payload,
        )

    except ValidationError:

        raise argparse.ArgumentTypeError(
            "Invalid discovery server name."
        ) from None

    return value


# ==================================================
# 3. COMMAND-LINE ARGUMENTS
# ==================================================

def valid_loss(value: str) -> float:
    """Validate simulated UDP packet loss."""

    try:
        loss = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "Loss must be a number."
        ) from None

    if not 0.0 <= loss <= 1.0:
        raise argparse.ArgumentTypeError(
            "Loss must be between 0 and 1."
        )

    return loss

def parse_server_args(
    argv: Sequence[str] | None = None,
) -> ServerConfig:
    """Parse command-line server configuration."""

    parser = argparse.ArgumentParser(
        description=(
            "LTM15 - VietType Race Network Server"
        )
    )

    parser.add_argument(
        "--host",
        type=ipv4_address,
        default=DEFAULT_SERVER_HOST,
        help="IPv4 bind address.",
    )

    parser.add_argument(
        "--port",
        type=valid_port,
        required=True,
        help="TCP listening port.",
    )

    parser.add_argument(
        "--max-client",
        type=positive_integer,
        default=DEFAULT_MAX_CLIENTS,
        help="Maximum concurrent clients.",
    )

    parser.add_argument(
        "--udp-port",
        type=valid_port,
        default=None,
        help=(
            "UDP discovery port. "
            "Omit to disable discovery."
        ),
    )

    parser.add_argument(
        "--server-name",
        type=valid_server_name,
        default="VietType Race",
        help="Server name advertised in HERE messages.",
    )

    parser.add_argument(
        "--loss",
        type=valid_loss,
        default=0.0,
        help=(
            "Simulated UDP HERE packet loss "
            "probability between 0 and 1."
        ),
    )

    parser.add_argument(
        "--enable-guest",
        action="store_true",
        help="Enable VTRP HELLO negotiation and Guest sessions.",
    )

    parser.add_argument(
        "--postgres-accounts",
        action="store_true",
        help="Use PostgreSQL for accounts, races, and admin instead of default SQLite.",
    )

    parser.add_argument(
        "--sqlite-accounts",
        action="store_true",
        help="Use default SQLite persistence without enabling Guest sessions.",
    )

    parser.add_argument(
        "--sqlite-db",
        default=DEFAULT_SQLITE_DB_PATH,
        help=f"SQLite database path when PostgreSQL is not enabled (default: {DEFAULT_SQLITE_DB_PATH}).",
    )

    parser.add_argument(
        "--no-db",
        action="store_true",
        help="Disable persistent database storage (memory-only with --enable-guest).",
    )

    args = parser.parse_args(argv)

    if args.loss > 0 and args.udp_port is None:
        parser.error(
            "--loss requires --udp-port."
        )

    if args.postgres_accounts and args.no_db:
        parser.error(
            "--postgres-accounts cannot be combined with --no-db."
        )

    if args.postgres_accounts and args.sqlite_accounts:
        parser.error(
            "--postgres-accounts cannot be combined with --sqlite-accounts."
        )

    if args.sqlite_accounts and args.no_db:
        parser.error(
            "--sqlite-accounts cannot be combined with --no-db."
        )

    use_sqlite = (
        not args.postgres_accounts
        and not args.no_db
        and (args.enable_guest or args.sqlite_accounts)
    )
    sqlite_path = str(args.sqlite_db) if use_sqlite else None

    return ServerConfig(
        host=args.host,
        port=args.port,
        max_clients=args.max_client,
        udp_port=args.udp_port,
        server_name=args.server_name,
        loss=args.loss,
        enable_guest=args.enable_guest,
        postgres_accounts=args.postgres_accounts,
        sqlite_path=sqlite_path,
    )
