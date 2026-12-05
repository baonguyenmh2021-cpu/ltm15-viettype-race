"""Translate TCP connection callbacks into ordered application events."""

import logging
from threading import Event, Lock
from typing import Literal

from common.commands import ClientCommand
from common.protocol import DecodedMessage, ProtocolError
from common.validators import ValidationError
from server.application.event_admission import AdmissionStatus, EventAdmission
from server.application.events import (
    ConnectedPayload, DisconnectPayload, EventDraft, EventType,
)
from server.config import ServerConfig
from server.network.connection import Connection
from server.network.tcp_server import TCPServer


LOGGER = logging.getLogger(__name__)


class NetworkAdapter:
    """Own TCP ingestion. The supervisor owns the listener thread and its join.

    Keep admission open until the listener returns and cleanup events are posted.
    Control admission failure stops TCP and is reported by serve_forever().
    """

    def __init__(self, config: ServerConfig, admission: EventAdmission) -> None:
        self.admission = admission
        self._ingress_lock = Lock()
        self._ingress_open = True
        self.server = TCPServer(
            config,
            self._command,
            self._violation,
            on_connected=self._connect,
            on_disconnected=self._disconnect,
        )
        self._control_failed = Event()

    def serve_forever(self) -> None:
        self.server.serve_forever()
        if self._control_failed.is_set():
            raise RuntimeError("TCP application control event was rejected")

    def stop_ingress(self) -> None:
        """Pause application intake while existing connections remain open."""
        with self._ingress_lock:
            self._ingress_open = False
            self.server.manager.stop_accepting()

    def stop(self) -> None:
        self.server.stop()

    def disconnect(self, connection_id: str, reason: str) -> None:
        connection = self.server.manager.get(connection_id)
        if connection is not None:
            connection.close(reason)

    def _admit(self, event: EventDraft) -> AdmissionStatus:
        status = self.admission.admit(event).status
        if status is not AdmissionStatus.ACCEPTED and event.is_control:
            # TCPServer joins receive workers before returning, so failures
            # recorded on any producer thread are visible to the supervisor.
            self._control_failed.set()
            LOGGER.error("TCP control admission rejected: type=%s status=%s",
                         event.event_type.value, status.value)
            self.admission.stop_normal()
            self.stop()
        return status

    def _connect(self, connection: Connection) -> bool:
        host, port = connection.address
        event = EventDraft(
            event_type=EventType.CONNECTED,
            connection_id=connection.connection_id,
            payload=ConnectedPayload(host, port),
        )
        return self._admit_ingress(connection, event) is AdmissionStatus.ACCEPTED

    def _admit_ingress(self, connection: Connection, event: EventDraft) -> AdmissionStatus | None:
        with self._ingress_lock:
            if not self._ingress_open or self.server.is_stopping or connection.is_closed:
                return None
            return self._admit(event)

    def _command(self, connection: Connection, message: DecodedMessage) -> Literal[False] | None:
        status = self._admit_ingress(
            connection, EventDraft.from_command(connection.connection_id, message),
        )
        if status not in (None, AdmissionStatus.ACCEPTED, AdmissionStatus.NORMAL_STOPPED):
            connection.close(f"Command admission rejected: {status.value}")
        if status is AdmissionStatus.ACCEPTED and message.command is ClientCommand.QUIT:
            # Preserve the write side for the final reply, even if the peer sent FIN.
            return False
        return None

    def _violation(self, connection: Connection, error: ProtocolError | ValidationError) -> None:
        status = self._admit_ingress(
            connection, EventDraft.from_protocol_error(connection.connection_id, error),
        )
        if status not in (None, AdmissionStatus.ACCEPTED):
            connection.close("Protocol event admission rejected")

    def _disconnect(self, connection: Connection) -> None:
        self._admit(EventDraft(
            event_type=EventType.DISCONNECT,
            connection_id=connection.connection_id,
            payload=DisconnectPayload(connection.close_reason or "Connection closed"),
        ))
