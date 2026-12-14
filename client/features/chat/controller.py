"""Client controller for LIST_ONLINE, CHAT_ROOM, CHAT_PRIVATE, CHAT_GLOBAL, and live chat events."""

from dataclasses import dataclass
import queue
import time

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand, ServerMessage
from common.constants import MAX_CHAT_LENGTH
from common.enums import ActivityState, Role
from common.error_codes import ErrorCode
from common.protocol import DecodedMessage
from common.validators import ValidationError


_COMM_EVENTS = frozenset({
    ServerMessage.ONLINE_UPDATE,
    ServerMessage.CHAT_MESSAGE,
    ServerMessage.PRIVATE_MESSAGE,
    ServerMessage.GLOBAL_MESSAGE,
})

_CHAT_ERRORS = {
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.NOT_IN_ROOM: "Bạn không còn ở trong phòng này.",
    ErrorCode.EMPTY_MESSAGE: "Nội dung tin nhắn không được để trống.",
    ErrorCode.CHAT_TOO_LONG: f"Tin nhắn tối đa {MAX_CHAT_LENGTH} ký tự.",
    ErrorCode.RECIPIENT_OFFLINE: "Người nhận hiện không trực tuyến.",
    ErrorCode.CHAT_DISABLED: "Máy chủ chưa bật tính năng chat.",
    ErrorCode.INVALID_ARGUMENT: "Không thể gửi tin nhắn này.",
}


class ChatError(RuntimeError):
    """Expected error returned by LIST_ONLINE, CHAT_ROOM, or CHAT_PRIVATE."""

    def __init__(self, message: str, *, code: ErrorCode | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class OnlineUser:
    session_id: str
    name: str
    role: Role
    activity: ActivityState


@dataclass(frozen=True, slots=True)
class RoomChatMessage:
    room_id: str
    sender_id: str
    sender_name: str
    content: str
    sent_at: str


@dataclass(frozen=True, slots=True)
class PrivateChatMessage:
    sender_id: str
    sender_name: str
    recipient_id: str
    content: str
    sent_at: str


@dataclass(frozen=True, slots=True)
class GlobalChatMessage:
    sender_id: str
    sender_name: str
    content: str
    sent_at: str


def parse_online_users(payload: dict[str, object]) -> tuple[OnlineUser, ...]:
    return tuple(
        OnlineUser(
            session_id=row["id"],
            name=row["name"],
            role=Role(row["role"]),
            activity=ActivityState(row["activity"]),
        )
        for row in payload["users"]
    )


def parse_room_chat(payload: dict[str, object]) -> RoomChatMessage:
    return RoomChatMessage(
        room_id=payload["room_id"],
        sender_id=payload["sender_id"],
        sender_name=payload["sender_name"],
        content=payload["content"],
        sent_at=payload["sent_at"],
    )


def parse_private_chat(payload: dict[str, object]) -> PrivateChatMessage:
    return PrivateChatMessage(
        sender_id=payload["sender_id"],
        sender_name=payload["sender_name"],
        recipient_id=payload["recipient_id"],
        content=payload["content"],
        sent_at=payload["sent_at"],
    )


def parse_global_chat(payload: dict[str, object]) -> GlobalChatMessage:
    return GlobalChatMessage(
        sender_id=payload["sender_id"],
        sender_name=payload["sender_name"],
        content=payload["content"],
        sent_at=payload["sent_at"],
    )


class ChatController:
    """Manage online presence and room/private chat without dropping pushed events."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self._events: queue.SimpleQueue[DecodedMessage] = queue.SimpleQueue()
        if hasattr(session, "add_event_observer"):
            session.add_event_observer(self._on_session_event)
        elif hasattr(session, "set_event_observer"):
            session.set_event_observer(self._on_session_event)

    def close(self) -> None:
        if hasattr(self._session, "remove_event_observer"):
            self._session.remove_event_observer(self._on_session_event)
        elif hasattr(self._session, "set_event_observer"):
            self._session.set_event_observer(None)

    def list_online(self) -> tuple[OnlineUser, ...]:
        data = self._request(ClientCommand.LIST_ONLINE, {})
        return parse_online_users(data)

    @staticmethod
    def _clean_chat_content(content: str) -> str:
        cleaned = content.strip()
        if not cleaned:
            raise ChatError("Nhập nội dung tin nhắn trước khi gửi.", code=ErrorCode.EMPTY_MESSAGE)
        if len(cleaned) > MAX_CHAT_LENGTH:
            raise ChatError(f"Tin nhắn tối đa {MAX_CHAT_LENGTH} ký tự.", code=ErrorCode.CHAT_TOO_LONG)
        return cleaned

    def send_room_chat(self, room_id: str, content: str) -> None:
        cleaned = self._clean_chat_content(content)
        self._request(ClientCommand.CHAT_ROOM, {"room_id": room_id, "content": cleaned})

    def send_private_chat(self, recipient_id: str, content: str) -> PrivateChatMessage:
        cleaned = self._clean_chat_content(content)
        data = self._request(
            ClientCommand.CHAT_PRIVATE,
            {"recipient_id": recipient_id, "content": cleaned},
        )
        return PrivateChatMessage(
            sender_id="self",
            sender_name="Bạn",
            recipient_id=data["recipient_id"],
            content=data["content"],
            sent_at=data["sent_at"],
        )

    def send_global_chat(self, content: str) -> GlobalChatMessage:
        cleaned = self._clean_chat_content(content)
        data = self._request(ClientCommand.CHAT_GLOBAL, {"content": cleaned})
        return GlobalChatMessage(
            sender_id="self",
            sender_name="Bạn",
            content=data["content"],
            sent_at=data["sent_at"],
        )

    def poll_events(self) -> tuple[DecodedMessage, ...]:
        if self._session.is_ready:
            batch = self._session.poll()
            if batch.disconnected:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        drained: list[DecodedMessage] = []
        while True:
            try:
                drained.append(self._events.get_nowait())
            except queue.Empty:
                break
        return tuple(drained)

    def _on_session_event(self, message: DecodedMessage) -> None:
        if message.command in _COMM_EVENTS:
            self._events.put(message)

    def _request(self, command: ClientCommand, payload: dict[str, object]) -> dict[str, object]:
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(command, payload)
        except ValidationError:
            raise ChatError("Nội dung tin nhắn không hợp lệ.") from None
        except RuntimeError as error:
            if not self._session.is_ready:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.") from None
            if isinstance(error, RequestSubmissionError):
                raise ChatError("Chưa gửi được tin nhắn. Vui lòng thử lại.") from None
            raise

        while True:
            batch = self._session.poll()
            for item in batch.items:
                if isinstance(item, RequestResult) and item.request == request:
                    return self._read_result(item)
            if batch.disconnected:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
            time.sleep(0.02)

    def _read_result(self, result: RequestResult) -> dict[str, object]:
        if result.status is RequestStatus.CANCELLED:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        if result.status is RequestStatus.TIMEOUT:
            self._session.close()
            raise ConnectionError("Máy chủ chưa phản hồi yêu cầu chat. Hãy kết nối lại.")
        response = result.response
        if result.status is RequestStatus.ERR and response is not None:
            code = response.error_code
            message = _CHAT_ERRORS.get(code, "Máy chủ từ chối yêu cầu.")
            raise ChatError(f"{message} (VTRP {code})", code=code)
        if result.succeeded and response is not None:
            data = response.payload.get("data")
            if isinstance(data, dict):
                return data
        self._session.close()
        raise ConnectionError("Phản hồi chat từ máy chủ không hợp lệ. Hãy kết nối lại.")
