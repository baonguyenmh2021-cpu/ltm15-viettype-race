"""Compose the TCP/UDP services and the application lifecycle."""

import logging
import time
from collections.abc import Callable
from threading import Event, Thread

from common.commands import ClientCommand
from common.constants import PROTOCOL_VERSION
from common.enums import Role
from common.error_codes import ErrorCode
from server.application.authorization import AuthorizationService
from server.application.command_dispatcher import (
    CommandContext, CommandDispatcher, CommandOutcome, CommandRejected,
)
from server.application.coordinator import ApplicationCoordinator
from server.application.event_admission import EventAdmission
from server.application.event_publisher import EventPublisher
from server.application.events import ApplicationEvent, EventType
from server.application.lifecycle import ApplicationLifecycle, POLL_INTERVAL
from server.application.network_adapter import NetworkAdapter
from server.application.session_registry import SessionRegistry
from server.config import ServerConfig
from server.network.udp_discovery import UDPDiscoveryServer

LOGGER = logging.getLogger(__name__)
STARTUP_TIMEOUT_SECONDS = 5.0
DIAGNOSTIC_MODE = "NETWORK_SMOKE_TEST"


def hello_data() -> dict[str, str]:
    return {"version": PROTOCOL_VERSION, "mode": DIAGNOSTIC_MODE}


def diagnostic_rejection(command: ClientCommand, version: object) -> str | None:
    if command is not ClientCommand.HELLO:
        return "Business services not available"
    if version != PROTOCOL_VERSION:
        return "Protocol version mismatch"
    return None


class ServerRuntime:
    """Run the VTRP diagnostic or Guest application on the coordinator."""

    def __init__(self, config: ServerConfig) -> None:
        self._config = config
        self._admission = EventAdmission()
        self.network = NetworkAdapter(config, self._admission)
        self._discovery: UDPDiscoveryServer | None = None
        self._threads: list[Thread] = []
        self._producer_failed = Event()
        self._shutdown_requested = Event()
        self.ready = Event()

        handlers = {
            EventType.CONNECTED: self._on_connected,
            EventType.DISCONNECT: self._on_disconnect,
            EventType.COMMAND: self._on_command,
            EventType.PROTOCOL_VIOLATION: self._on_violation,
            EventType.SHUTDOWN: self._on_shutdown,
            EventType.TIMER: self._unexpected_event,
            EventType.WORKER_COMPLETED: self._unexpected_event,
            EventType.PERSISTENCE_COMPLETED: self._unexpected_event,
        }
        self._coordinator = ApplicationCoordinator(self._admission, handlers)
        self._sessions = SessionRegistry(assert_owner=self._coordinator.assert_owner_thread)
        self.lifecycle = ApplicationLifecycle(
            self._admission, self._coordinator, None,
            start_producers=self._start_producers,
            stop_ingress=self._stop_ingress,
            quiesce_producers=self._quiesce_producers,
            disconnect=self.network.disconnect,
            disconnect_capacity=config.max_clients,
        )
        publisher = EventPublisher(
            self.network.server.manager,
            resolve_audience=lambda *_: (),
            request_disconnect=self.lifecycle.request_disconnect,
            assert_owner=self._coordinator.assert_owner_thread,
        )
        if config.enable_guest:
            authorization = AuthorizationService(
                self._sessions.lookup_connection,
                lookup_session=self._sessions.lookup_session,
                assert_owner=self._coordinator.assert_owner_thread,
            )
            routes = {ClientCommand.HELLO: self._hello, ClientCommand.GUEST: self._guest}
            authorize = authorization.authorize
        else:
            routes = {ClientCommand.HELLO: lambda _: CommandOutcome.ok(hello_data())}

            def authorize(context: CommandContext) -> None:
                # _on_command admits only the version-checked diagnostic HELLO.
                if context.command is not ClientCommand.HELLO:
                    raise CommandRejected(ErrorCode.FEATURE_DISABLED)

        self._dispatcher = CommandDispatcher(
            routes,
            authorize=authorize,
            assert_owner=self._coordinator.assert_owner_thread,
            on_result=publisher.handle_result,
        )

    def _hello(self, context: CommandContext) -> CommandOutcome:
        if context.payload.body["version"] != PROTOCOL_VERSION:
            raise CommandRejected(ErrorCode.VERSION_MISMATCH)
        self._sessions.complete_hello(context.connection_id)
        return CommandOutcome.ok({
            "version": PROTOCOL_VERSION,
            "server_name": self._config.server_name,
        })

    def _guest(self, context: CommandContext) -> CommandOutcome:
        nickname = context.payload.body["nickname"]
        session = self._sessions.open_session(
            context.connection_id, role=Role.GUEST, nickname=nickname,
        )
        return CommandOutcome.ok({
            "session_id": session.session_id,
            "display_name": nickname,
            "role": Role.GUEST.value,
        })

    def _on_connected(self, event: ApplicationEvent) -> None:
        self._sessions.connected(event.connection_id)

    def _on_disconnect(self, event: ApplicationEvent) -> None:
        self._sessions.disconnected(event.connection_id)

    def _close(self, connection_id: str, reason: str) -> None:
        # Suppress queued commands while the supervisor closes the socket.
        self._sessions.disconnected(connection_id)
        self.lifecycle.request_disconnect(connection_id, reason)

    def _on_command(self, event: ApplicationEvent) -> None:
        connection_id = event.connection_id
        if self._sessions.lookup_connection(connection_id) is None:
            return
        command = event.payload.command
        LOGGER.info("Received: id=%s, command=%s", connection_id, command.value)
        if not self._config.enable_guest:
            reason = diagnostic_rejection(command, event.payload.body.get("version"))
            if reason is not None:
                self._close(connection_id, reason)
                return
        self._dispatcher.handle_event(event)

    def _on_violation(self, event: ApplicationEvent) -> None:
        connection_id = event.connection_id
        if self._sessions.lookup_connection(connection_id) is not None:
            LOGGER.warning("Protocol violation: id=%s, error=%s",
                           connection_id, event.payload.code.name)
            self._close(connection_id, "Invalid protocol message")

    def _on_shutdown(self, event: ApplicationEvent) -> None:
        # Ingress was stopped at the barrier. Keep tracking transport state
        # until each final DISCONNECT arrives.
        LOGGER.debug("Network shutdown barrier processed: sequence=%s", event.sequence)

    @staticmethod
    def _unexpected_event(event: ApplicationEvent) -> None:
        raise RuntimeError(f"Unexpected diagnostic event: {event.event_type.name}")

    def _start_service(self, name: str, serve: Callable[[], None], ready: Event) -> None:
        def run_service() -> None:
            try:
                serve()
            except Exception:
                self._producer_failed.set()
                LOGGER.exception("%s service failed", name)
                self.request_shutdown()

        thread = Thread(target=run_service, name=f"{name.lower()}-service")
        self._threads.append(thread)
        thread.start()
        deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
        while thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if ready.wait(min(remaining, POLL_INTERVAL)) and thread.is_alive():
                return
        raise RuntimeError(f"{name} service failed to become ready")

    def _start_producers(self) -> None:
        self._start_service("TCP", self.network.serve_forever, self.network.server.ready)
        if self._config.udp_port is not None:
            _, tcp_port = self.network.server.bound_address
            self._discovery = UDPDiscoveryServer(
                host=self._config.host,
                udp_port=self._config.udp_port,
                tcp_port=tcp_port,
                server_name=self._config.server_name,
                loss=self._config.loss,
            )
            self._start_service("UDP", self._discovery.serve_forever, self._discovery.ready)

    def _stop_ingress(self) -> None:
        self.network.stop_ingress()
        if self._discovery is not None:
            self._discovery.stop()

    def _quiesce_producers(self, timeout: float) -> bool:
        self.network.stop()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            if thread.ident is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

    def request_shutdown(self) -> None:
        """Wake the supervisor and stop on its thread."""
        self.lifecycle.request_shutdown()
        self._shutdown_requested.set()

    def run(self) -> bool:
        """Supervise startup and shutdown from the constructing thread."""
        if not self.lifecycle.start():
            return False
        try:
            LOGGER.info("NETWORK SERVICES READY")
            self.ready.set()
            while self.lifecycle.poll():
                if any(not thread.is_alive() for thread in self._threads):
                    self._producer_failed.set()
                    LOGGER.error("Network service stopped unexpectedly")
                    self.request_shutdown()
                    break
                self._shutdown_requested.wait(POLL_INTERVAL)
        except KeyboardInterrupt:
            LOGGER.info("Shutdown requested by user")
            self.request_shutdown()
        finally:
            report = self.lifecycle.shutdown()
        clean = report.clean and not self._producer_failed.is_set()
        if clean:
            LOGGER.info("NETWORK SERVICES STOPPED")
        return clean
