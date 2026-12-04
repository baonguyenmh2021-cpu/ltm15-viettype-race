
"""
LTM15 - VietType Race.

TCP and UDP server entry point.
Author: Nguyen

Temporary network diagnostic mode.
Business services will be integrated in N05 and N06.
"""

import logging
import threading
import time

from collections.abc import Sequence
from queue import Queue
from typing import Final

from common.commands import (
    ClientCommand,
    ServerMessage,
)

from common.constants import (
    DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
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

from server.network.udp_discovery import (
    UDPDiscoveryServer,
)


LOGGER = logging.getLogger(__name__)

STARTUP_TIMEOUT_SECONDS: Final[float] = 5.0

SUPERVISOR_POLL_SECONDS: Final[float] = 0.1

SERVICE_JOIN_TIMEOUT_SECONDS: Final[float] = (
    DEFAULT_SHUTDOWN_TIMEOUT_SECONDS + 2.0
)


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

    # Business operations are not available yet.

    if message.command != ClientCommand.HELLO:

        connection.close(
            "Business services not available"
        )

        return

    # Validate protocol version.

    if message.payload["version"] != PROTOCOL_VERSION:

        connection.close(
            "Protocol version mismatch"
        )

        return

    # Build diagnostic HELLO response.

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
# 4. NETWORK SERVICE SUPERVISOR
# ==================================================

def run_with_discovery(
    tcp_server: TCPServer,
    udp_server: UDPDiscoveryServer,
) -> None:
    """
    Run TCP and UDP services in one process.

    Start TCP first, then UDP discovery.

    Stop both services when either service fails
    or the user interrupts the main thread.
    """

    failures: Queue[
        tuple[str, Exception]
    ] = Queue()

    # ----------------------------------------------
    # 4.1. Service execution
    # ----------------------------------------------

    def run_service(
        name: str,
        service: TCPServer | UDPDiscoveryServer,
    ) -> None:

        try:

            service.serve_forever()

        except Exception as error:

            failures.put(
                (name, error)
            )

            LOGGER.exception(
                "%s service failed",
                name,
            )

    # ----------------------------------------------
    # 4.2. Wait until service is ready
    # ----------------------------------------------

    def wait_until_ready(
        service: TCPServer | UDPDiscoveryServer,
        thread: threading.Thread,
    ) -> None:

        deadline = (
            time.monotonic()
            + STARTUP_TIMEOUT_SECONDS
        )

        while time.monotonic() < deadline:

            if not thread.is_alive():

                raise RuntimeError(
                    f"{thread.name} stopped "
                    "during startup."
                )

            if service.ready.wait(
                timeout=SUPERVISOR_POLL_SECONDS
            ):

                if not thread.is_alive():

                    raise RuntimeError(
                        f"{thread.name} stopped "
                        "during startup."
                    )

                return

        raise RuntimeError(
            f"{thread.name} startup timed out."
        )

    # ----------------------------------------------
    # 4.3. Create service threads
    # ----------------------------------------------

    tcp_thread = threading.Thread(
        target=run_service,
        args=("TCP", tcp_server),
        name="tcp-listener",
        daemon=False,
    )

    udp_thread = threading.Thread(
        target=run_service,
        args=("UDP", udp_server),
        name="udp-discovery",
        daemon=False,
    )

    threads = (
        tcp_thread,
        udp_thread,
    )

    try:

        # ------------------------------------------
        # Step 1: Start TCP service.
        # ------------------------------------------

        tcp_thread.start()

        wait_until_ready(
            tcp_server,
            tcp_thread,
        )

        # ------------------------------------------
        # Step 2: Start UDP discovery.
        # ------------------------------------------

        udp_thread.start()

        wait_until_ready(
            udp_server,
            udp_thread,
        )

        LOGGER.info(
            "NETWORK SERVICES READY"
        )

        # ------------------------------------------
        # Step 3: Monitor both services.
        # ------------------------------------------

        while True:

            for thread in threads:

                if not thread.is_alive():

                    raise RuntimeError(
                        f"{thread.name} "
                        "stopped unexpectedly."
                    )

            time.sleep(
                SUPERVISOR_POLL_SECONDS
            )

    finally:

        # ------------------------------------------
        # Step 4: Request service shutdown.
        # ------------------------------------------

        LOGGER.info(
            "Stopping network services..."
        )

        udp_server.stop()

        tcp_server.stop()

        # ------------------------------------------
        # Step 5: Wait for service termination.
        # ------------------------------------------

        deadline = (
            time.monotonic()
            + SERVICE_JOIN_TIMEOUT_SECONDS
        )

        for thread in threads:

            if thread.ident is None:

                continue

            remaining = max(
                0.0,
                deadline - time.monotonic(),
            )

            thread.join(
                timeout=remaining
            )

        active_threads = [
            thread.name
            for thread in threads
            if thread.is_alive()
        ]

        if active_threads:

            raise RuntimeError(
                "Network shutdown timed out: "
                + ", ".join(active_threads)
            )

        # Both service threads have stopped.
        # No additional failures can be queued.

        if not failures.empty():

            name, error = failures.get_nowait()

            raise RuntimeError(
                f"{name} service failed."
            ) from error

        LOGGER.info(
            "NETWORK SERVICES STOPPED"
        )


# ==================================================
# 5. APPLICATION ENTRY POINT
# ==================================================

def main(
    argv: Sequence[str] | None = None,
) -> int:
    """Start the configured network services."""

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

    try:

        # ------------------------------------------
        # 5.1. Initialize TCP server.
        # ------------------------------------------

        tcp_server = TCPServer(
            config=config,
            on_message=handle_message,
            on_error=handle_error,
        )

        # ------------------------------------------
        # 5.2. TCP-only mode.
        # ------------------------------------------

        if config.udp_port is None:

            LOGGER.info(
                "UDP discovery: DISABLED"
            )

            tcp_server.serve_forever()

        # ------------------------------------------
        # 5.3. TCP + UDP mode.
        # ------------------------------------------

        else:

            LOGGER.info(
                "UDP discovery: ENABLED"
            )

            LOGGER.info(
                "UDP port=%d, Server name=%s",
                config.udp_port,
                config.server_name,
            )

            LOGGER.info(
                "Simulated UDP loss: %.1f%%",
                config.loss * 100,
            )

            # Create exactly one UDP discovery server.
            # Packet loss simulation is configured here.

            udp_server = UDPDiscoveryServer(
                host=config.host,
                udp_port=config.udp_port,
                tcp_port=config.port,
                server_name=config.server_name,
                loss=config.loss,
            )

            # Start and supervise both services.

            run_with_discovery(
                tcp_server,
                udp_server,
            )

    # ----------------------------------------------
    # 5.4. User-requested shutdown
    # ----------------------------------------------

    except KeyboardInterrupt:

        LOGGER.info(
            "Shutdown requested by user"
        )

        return 0

    # ----------------------------------------------
    # 5.5. Network errors
    # ----------------------------------------------

    except OSError:

        LOGGER.exception(
            "Network server socket error"
        )

        return 1

    # ----------------------------------------------
    # 5.6. Unexpected errors
    # ----------------------------------------------

    except Exception:

        LOGGER.exception(
            "Unexpected server failure"
        )

        return 1

    return 0


# ==================================================
# 6. MODULE EXECUTION
# ==================================================

if __name__ == "__main__":

    raise SystemExit(main())
