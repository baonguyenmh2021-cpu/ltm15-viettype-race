"""Read the lobby room list over the authenticated VTRP session."""

import time
from dataclasses import dataclass
from threading import Lock

from client.features.race.typing_engine import parse_char_mistakes
from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand, ServerMessage
from common.enums import Difficulty, ParticipantState, RaceState, RoomState, RoomType
from common.error_codes import ErrorCode
from common.models import RacePlayerProgress, RaceResultItem, RaceResultSnapshot, RoomMember, RoomSnapshot
from common.protocol import DecodedMessage
from common.validators import CAPACITY, DEFAULT_PAGE_SIZE, ROOM_NAME, ValidationError, is_identifier


_LIST_ERRORS = {
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.FORBIDDEN: "Phiên hiện tại không có quyền thực hiện thao tác này.",
    ErrorCode.FEATURE_DISABLED: "Máy chủ chưa bật chức năng này.",
    ErrorCode.INVALID_PAGINATION: "Trang yêu cầu không hợp lệ.",
    ErrorCode.ROOM_NOT_FOUND: "Phòng đã đóng. Hãy làm mới danh sách.",
    ErrorCode.ROOM_FULL: "Phòng đã đầy.",
    ErrorCode.WRONG_ROOM_PASSWORD: "Mật khẩu phòng không đúng.",
    ErrorCode.INVALID_STATE: "Không thể thực hiện thao tác ở trạng thái hiện tại.",
    ErrorCode.ALREADY_IN_ROOM: "Bạn đang ở trong một phòng.",
    ErrorCode.NOT_IN_ROOM: "Bạn không còn ở trong phòng này.",
    ErrorCode.NOT_ROOM_HOST: "Chỉ chủ phòng mới có thể thực hiện thao tác này.",
    ErrorCode.INVALID_CAPACITY: "Sức chứa phòng phải từ 2 đến 8 người.",
    ErrorCode.INVALID_DIFFICULTY: "Độ khó được chọn không hợp lệ.",
    ErrorCode.NO_AVAILABLE_TEXT: "Hiện chưa có đoạn văn phù hợp cho độ khó này.",
    ErrorCode.INVALID_RACE_ID: "Mã cuộc đua không hợp lệ.",
    ErrorCode.ALREADY_FINISHED: "Bạn đã hoàn thành cuộc đua này.",
    ErrorCode.RACE_TIMEOUT: "Đã quá thời hạn cuộc đua.",
    ErrorCode.INVALID_FINISH_LENGTH: "Nội dung chưa gõ tới từ cuối, dư từ hoặc vượt quá giới hạn độ dài.",
    ErrorCode.INVALID_DURATION: "Thời gian hoàn thành không hợp lệ.",
    ErrorCode.PARTICIPANT_DNF: "Bạn đã ở trạng thái DNF.",
}
_RACE_EVENT_MESSAGES = frozenset({
    ServerMessage.TEXT,
    ServerMessage.COUNTDOWN,
    ServerMessage.GO,
    ServerMessage.RACE,
    ServerMessage.RACE_CANCELLED,
    ServerMessage.RESULT,
    ServerMessage.SAVE_STATUS,
})


class LobbyError(ValueError):
    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class RoomSummary:
    room_id: str
    room_name: str
    room_type: RoomType
    difficulty: Difficulty
    state: RoomState
    player_count: int
    capacity: int


@dataclass(frozen=True, slots=True)
class RoomPage:
    page: int
    page_size: int
    total: int
    rooms: tuple[RoomSummary, ...]


class LobbyController:
    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self._event_lock = Lock()
        self._room_update: dict[str, object] | None = None
        self._race_events: list[DecodedMessage] = []
        self.last_finish_mistakes: tuple[tuple[str, int], ...] = ()
        self._observing = hasattr(session, "add_event_observer")
        if self._observing:
            session.add_event_observer(self._on_session_event)

    def close(self) -> None:
        """Unsubscribe this controller from ClientSession push events."""
        if self._observing and hasattr(self._session, "remove_event_observer"):
            self._session.remove_event_observer(self._on_session_event)

    def list_rooms(
        self, *, page: int = 1, search: str = "", difficulty: Difficulty | None = None,
    ) -> RoomPage:
        """Send one read-only request from the connection worker."""
        payload: dict[str, object] = {"page": page, "page_size": DEFAULT_PAGE_SIZE}
        if search:
            payload["search"] = search
        if difficulty is not None:
            payload["difficulty"] = difficulty.value
        return self._read_rooms(self._request(ClientCommand.LIST_ROOMS, payload), page)

    def create_room(
        self, *, name: str, capacity: int, room_type: RoomType, difficulty: Difficulty,
        password: str | None,
    ) -> RoomSnapshot:
        payload = {"room_name": name, "capacity": capacity, "room_type": room_type.value,
                   "difficulty": difficulty.value}
        if password is not None:
            payload["password"] = password
        return self._read_room_reply(ClientCommand.CREATE, payload)

    def join_room(self, room_id: str, password: str | None) -> RoomSnapshot:
        payload = {"room_id": room_id}
        if password is not None:
            payload["password"] = password
        return self._read_room_reply(ClientCommand.JOIN, payload)

    def leave_room(self, room_id: str) -> None:
        self._request(ClientCommand.LEAVE, {"room_id": room_id})
        with self._event_lock:
            self._room_update = None

    def set_ready(self, room_id: str, ready: bool) -> bool:
        """Tell the server this player is (not) ready; returns the confirmed flag."""
        command = ClientCommand.READY if ready else ClientCommand.UNREADY
        confirmed = self._request(command, {"room_id": room_id}).get("ready")
        if confirmed is not ready:
            self._session.close()
            raise ConnectionError("Máy chủ xác nhận trạng thái sẵn sàng không hợp lệ. Hãy kết nối lại.")
        return confirmed

    def set_difficulty(self, room_id: str, difficulty: Difficulty) -> RoomSnapshot:
        """Host only: change difficulty; the server clears every READY flag."""
        return self._read_room_reply(
            ClientCommand.SET_DIFFICULTY, {"room_id": room_id, "difficulty": difficulty.value},
        )

    def replay(self, room_id: str) -> RoomSnapshot:
        """Host only: reopen a FINISHED room back to WAITING."""
        return self._read_room_reply(ClientCommand.REPLAY, {"room_id": room_id})

    def send_progress(self, race_id: str, correct_chars: int) -> None:
        """Send a one-way PROGRESS update without blocking on a reply."""
        if not self._session.is_ready:
            return
        self._session.send_one_way(
            ClientCommand.PROGRESS,
            {"race_id": race_id, "correct_chars": correct_chars},
        )

    def submit_finish(self, race_id: str, content: str) -> RaceResultItem:
        """Send FINISH and return the official server-scored participant result."""
        data = self._request(ClientCommand.FINISH, {"race_id": race_id, "content": content})
        self.last_finish_mistakes = parse_char_mistakes(data.get("mistakes"))
        try:
            return RaceResultItem(
                id="",
                name="",
                rank=data["rank"],
                wpm=float(data["wpm"]) if data["wpm"] is not None else None,
                accuracy=float(data["accuracy"]) if data["accuracy"] is not None else None,
                duration_ms=data["duration_ms"],
                status=ParticipantState(data["status"]),
            )
        except (KeyError, TypeError, ValueError):
            self._session.close()
            raise ConnectionError("Máy chủ trả kết quả FINISH không hợp lệ. Hãy kết nối lại.") from None

    def get_result(self, race_id: str) -> RaceResultSnapshot:
        """Request official RESULT snapshot for a finished race."""
        data = self._request(ClientCommand.GET_RESULT, {"race_id": race_id})
        return parse_race_result(data)

    def _read_room_reply(self, command: ClientCommand, payload: dict[str, object]) -> RoomSnapshot:
        data = self._request(command, payload)
        try:
            snapshot = _read_snapshot(data)
            if command is ClientCommand.JOIN and snapshot.room_id != payload["room_id"]:
                raise ValueError
            return snapshot
        except (KeyError, ValueError):
            self._session.close()
            raise ConnectionError("Máy chủ trả trạng thái phòng không hợp lệ. Hãy kết nối lại.") from None

    def poll_room(self, room_id: str) -> RoomSnapshot | None:
        """Read pushed snapshots when the connection worker is idle."""
        batch = self._session.poll()
        if batch.disconnected:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        if not self._observing:
            self._collect_updates(batch.items)
        with self._event_lock:
            update, self._room_update = self._room_update, None
        if update is None or update.get("room_id") != room_id:
            return None
        try:
            return _read_snapshot(update)
        except (KeyError, ValueError):
            raise ConnectionError("Máy chủ gửi trạng thái phòng không hợp lệ.") from None

    def poll_race_events(self) -> tuple[DecodedMessage, ...]:
        """Return and clear buffered race lifecycle events (TEXT, COUNTDOWN, GO, etc.)."""
        with self._event_lock:
            if not self._race_events:
                return ()
            events = tuple(self._race_events)
            self._race_events.clear()
            return events

    def clear_pending_events(self) -> None:
        with self._event_lock:
            self._room_update = None
            self._race_events.clear()

    def _on_session_event(self, message: DecodedMessage) -> None:
        self._collect_updates((message,))

    def _collect_updates(self, items: tuple[RequestResult | DecodedMessage, ...]) -> None:
        with self._event_lock:
            for item in items:
                if isinstance(item, DecodedMessage):
                    if item.command is ServerMessage.ROOM_UPDATE:
                        self._room_update = item.payload
                    elif item.command in _RACE_EVENT_MESSAGES:
                        self._race_events.append(item)

    def _request(self, command: ClientCommand, payload: dict[str, object]) -> dict[str, object]:
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(command, payload)
        except ValidationError as error:
            message = {
                "search": "Tên phòng cần tìm không hợp lệ.",
                "room_name": "Nhập tên phòng từ 1 đến 50 ký tự.",
                "capacity": "Phòng phải chứa từ 2 đến 8 người.",
                "password": "Nhập mật khẩu phòng hợp lệ.",
            }.get(error.field, "Thông tin gửi lên máy chủ không hợp lệ.")
            raise LobbyError(message) from None
        except RuntimeError as error:
            if not self._session.is_ready:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.") from None
            if isinstance(error, RequestSubmissionError):
                raise LobbyError("Chưa gửi được yêu cầu. Vui lòng thử lại.") from None
            raise

        while True:
            batch = self._session.poll()
            if batch.disconnected:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
            if not self._observing:
                self._collect_updates(batch.items)
            for item in batch.items:
                if isinstance(item, RequestResult) and item.request == request:
                    return self._read_result(item, command)
            time.sleep(0.02)

    def _read_result(self, result: RequestResult, command: ClientCommand) -> dict[str, object]:
        if result.status is RequestStatus.CANCELLED:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        if result.status is RequestStatus.TIMEOUT:
            if command is ClientCommand.LIST_ROOMS:
                raise LobbyError("Máy chủ chưa trả danh sách phòng. Bạn có thể làm mới để thử lại.")
            self._session.close()
            raise ConnectionError("Máy chủ chưa xác nhận thao tác phòng. Hãy kết nối lại.")
        response = result.response
        if result.status is RequestStatus.ERR and response is not None:
            code = response.error_code
            message = _LIST_ERRORS.get(code, "Máy chủ từ chối yêu cầu.")
            raise LobbyError(f"{message} (VTRP {code})", code=code)
        if result.succeeded and response is not None:
            data = response.payload.get("data")
            if isinstance(data, dict):
                return data
        self._session.close()
        raise ConnectionError("Phản hồi của máy chủ không hợp lệ. Hãy kết nối lại.")

    @staticmethod
    def _read_rooms(data: dict[str, object], requested_page: int) -> RoomPage:
        try:
            page, page_size, total, rows = (
                data["page"], data["page_size"], data["total"], data["rooms"],
            )
            if (type(page) is not int or page != requested_page
                    or type(page_size) is not int or page_size != DEFAULT_PAGE_SIZE
                    or type(total) is not int or total < 0 or not isinstance(rows, list)
                    or len(rows) > max(0, min(page_size, total - (page - 1) * page_size))):
                raise ValueError
            rooms = tuple(_read_room(row) for row in rows)
            if len({room.room_id for room in rooms}) != len(rooms):
                raise ValueError
            return RoomPage(page, page_size, total, rooms)
        except (KeyError, ValueError):
            raise LobbyError("Danh sách phòng từ máy chủ không hợp lệ.") from None


def _read_snapshot(data: dict[str, object]) -> RoomSnapshot:
    room_id, name, host, capacity, rows, wait_ms = (
        data["room_id"], data["room_name"], data["host_id"], data["capacity"], data["members"],
        data.get("wait_remaining_ms"),
    )
    if (not is_identifier(room_id) or not ROOM_NAME.check(name) or not CAPACITY.check(capacity)
            or not isinstance(rows, list) or not 1 <= len(rows) <= capacity
            or (wait_ms is not None and (type(wait_ms) is not int or wait_ms < 0))):
        raise ValueError
    members = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        member_id, member_name, ready = row["id"], row["name"], row["ready"]
        if (not is_identifier(member_id) or not isinstance(member_name, str)
                or not member_name.strip() or type(ready) is not bool):
            raise ValueError
        members.append(RoomMember(member_id, member_name, ready))
    ids = {member.id for member in members}
    if not is_identifier(host) or host not in ids or len(ids) != len(members):
        raise ValueError
    return RoomSnapshot(
        room_id, RoomState(data["state"]), tuple(members), host, capacity,
        Difficulty(data["difficulty"]), name, wait_ms,
    )


def _read_room(row: object) -> RoomSummary:
    if not isinstance(row, dict):
        raise ValueError
    room_id, name, count, capacity = (
        row["room_id"], row["room_name"], row["player_count"], row["capacity"],
    )
    if (not is_identifier(room_id) or not ROOM_NAME.check(name) or not CAPACITY.check(capacity)
            or type(count) is not int or not 0 <= count <= capacity):
        raise ValueError
    return RoomSummary(
        room_id, name, RoomType(row["room_type"]), Difficulty(row["difficulty"]),
        RoomState(row["state"]), count, capacity,
    )


def parse_race_progress(payload: dict[str, object]) -> tuple[RacePlayerProgress, ...]:
    """Parse a ServerMessage.RACE payload into RacePlayerProgress DTOs."""
    return tuple(
        RacePlayerProgress(
            id=row["id"],
            name=row["name"],
            correct_chars=row["correct_chars"],
            progress=float(row["progress"]),
            status=ParticipantState(row["status"]),
        )
        for row in payload["players"]
    )


def parse_race_result(payload: dict[str, object]) -> RaceResultSnapshot:
    """Parse a ServerMessage.RESULT payload into RaceResultSnapshot."""
    items = tuple(
        RaceResultItem(
            id=row["id"],
            name=row["name"],
            rank=row["rank"],
            wpm=float(row["wpm"]) if row["wpm"] is not None else None,
            accuracy=float(row["accuracy"]) if row["accuracy"] is not None else None,
            duration_ms=row["duration_ms"],
            status=ParticipantState(row["status"]),
        )
        for row in payload["results"]
    )
    return RaceResultSnapshot(
        race_id=payload["race_id"],
        state=RaceState(payload["state"]),
        results=items,
    )
