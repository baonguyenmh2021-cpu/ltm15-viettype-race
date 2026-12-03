
"""
LTM15 - VietType Race.

TCP server configuration.
Author: Nguyen
"""

import argparse

from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address

from common.constants import (
    DEFAULT_SERVER_HOST,
    DEFAULT_MAX_CLIENTS,
)


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """Immutable TCP server configuration."""

    host: str
    port: int
    max_clients: int


def ipv4_address(value: str) -> str:
    """Validate an IPv4 bind address."""

    try:
        return str(IPv4Address(value))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "Host must be a valid IPv4 address."
        ) from None


def valid_port(value: str) -> int:
    """Validate a TCP port number."""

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


def parse_server_args(
    argv: Sequence[str] | None = None,
) -> ServerConfig:
    """Parse command-line server configuration."""

    parser = argparse.ArgumentParser(
        description="LTM15 - VietType Race TCP Server"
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

    args = parser.parse_args(argv)

    return ServerConfig(
        host=args.host,
        port=args.port,
        max_clients=args.max_client,
    )
