"""Read the lobby room list over the authenticated VTRP session."""

import time
from dataclasses import dataclass

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand
from common.enums import Difficulty, RoomState, RoomType
from common.error_codes import ErrorCode
from common.validators import CAPACITY, DEFAULT_PAGE_SIZE, ROOM_NAME, ValidationError, is_identifier


_LIST_ERRORS = {
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.FORBIDDEN: "Phiên hiện tại không có quyền xem danh sách phòng.",
    ErrorCode.FEATURE_DISABLED: "Máy chủ chưa bật danh sách phòng.",
    ErrorCode.INVALID_PAGINATION: "Trang yêu cầu không hợp lệ.",
}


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

    def list_rooms(
        self, *, page: int = 1, search: str = "", difficulty: Difficulty | None = None,
    ) -> RoomPage:
        """Send one read-only request from the connection worker."""
        payload: dict[str, object] = {"page": page, "page_size": DEFAULT_PAGE_SIZE}
        if search:
            payload["search"] = search
        if difficulty is not None:
            payload["difficulty"] = difficulty.value
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(ClientCommand.LIST_ROOMS, payload)
        except ValidationError as error:
            message = ("Tên phòng cần tìm không hợp lệ." if error.field == "search"
                       else "Bộ lọc hoặc trang yêu cầu không hợp lệ.")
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
            for item in batch.items:
                if isinstance(item, RequestResult) and item.request == request:
                    return self._read_rooms(item, page)
            time.sleep(0.02)

    @staticmethod
    def _read_rooms(result: RequestResult, requested_page: int) -> RoomPage:
        if result.status is RequestStatus.CANCELLED:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        if result.status is RequestStatus.TIMEOUT:
            raise LobbyError("Máy chủ chưa trả danh sách phòng. Bạn có thể làm mới để thử lại.")
        response = result.response
        if result.status is RequestStatus.ERR and response is not None:
            code = response.error_code
            message = _LIST_ERRORS.get(code, "Máy chủ từ chối yêu cầu danh sách phòng.")
            raise LobbyError(f"{message} (VTRP {code})", code=code)
        if result.succeeded and response is not None:
            try:
                data = response.payload["data"]
                if not isinstance(data, dict):
                    raise ValueError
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
                pass
        raise LobbyError("Danh sách phòng từ máy chủ không hợp lệ.")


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
