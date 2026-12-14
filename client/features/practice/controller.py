"""Client controller for Solo Practice (PRACTICE_START/FINISH/CANCEL, GET_PRACTICE_HISTORY)."""

import time
from dataclasses import dataclass
from threading import Lock

from client.features.race.typing_engine import parse_char_mistakes
from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand, ServerMessage
from common.enums import Difficulty
from common.error_codes import ErrorCode
from common.protocol import DecodedMessage
from common.validators import DEFAULT_PAGE_SIZE, ValidationError


_PRACTICE_EVENTS = frozenset({
    ServerMessage.PRACTICE_TEXT,
    ServerMessage.PRACTICE_COUNTDOWN,
    ServerMessage.PRACTICE_GO,
    ServerMessage.PRACTICE_TIMEOUT,
})

_PRACTICE_ERRORS = {
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.FORBIDDEN: "Chỉ tài khoản Player mới xem được lịch sử luyện tập.",
    ErrorCode.FEATURE_DISABLED: "Máy chủ chưa bật lưu trữ lịch sử luyện tập.",
    ErrorCode.DATABASE_UNAVAILABLE: "Cơ sở dữ liệu hiện không khả dụng.",
    ErrorCode.INVALID_STATE: "Không thể thực hiện thao tác luyện tập ở trạng thái hiện tại.",
    ErrorCode.NO_AVAILABLE_TEXT: "Chưa có đoạn văn cho độ khó này.",
    ErrorCode.PRACTICE_ALREADY_ACTIVE: "Bạn đang có một lượt luyện tập chưa kết thúc.",
    ErrorCode.PRACTICE_NOT_FOUND: "Không tìm thấy phiên luyện tập.",
    ErrorCode.PRACTICE_ALREADY_FINISHED: "Lượt luyện tập này đã kết thúc.",
    ErrorCode.PRACTICE_TIMEOUT: "Đã hết thời gian luyện tập.",
    ErrorCode.INVALID_FINISH_LENGTH: "Nội dung chưa gõ tới từ cuối, dư từ hoặc vượt quá giới hạn độ dài.",
    ErrorCode.INVALID_DURATION: "Thời gian hoàn thành không hợp lệ.",
}


class PracticeError(RuntimeError):
    """Expected error returned while running or querying Solo Practice."""

    def __init__(self, message: str, *, code: ErrorCode | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class PracticeStarted:
    practice_id: str
    difficulty: Difficulty
    state: str


@dataclass(frozen=True, slots=True)
class PracticeGhost:
    name: str
    wpm: float
    accuracy: float
    correct_chars: int
    duration_ms: int


def parse_practice_ghost(raw: object) -> PracticeGhost | None:
    if not isinstance(raw, dict):
        return None
    try:
        name = str(raw["name"])
        wpm = float(raw["wpm"])
        accuracy = float(raw["accuracy"])
        correct_chars = int(raw["correct_chars"])
        duration_ms = int(raw["duration_ms"])
    except (KeyError, TypeError, ValueError):
        return None
    if duration_ms <= 0:
        return None
    return PracticeGhost(
        name=name,
        wpm=wpm,
        accuracy=accuracy,
        correct_chars=correct_chars,
        duration_ms=duration_ms,
    )


@dataclass(frozen=True, slots=True)
class PracticeFinishResult:
    practice_id: str
    status: str
    wpm: float
    accuracy: float
    correct_chars: int
    total_chars: int
    duration_ms: int
    saved: bool
    mistakes: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class PracticeHistoryEntry:
    practice_id: str
    title: str
    difficulty: Difficulty
    total_chars: int
    correct_chars: int
    wpm: float
    accuracy: float
    duration_ms: int
    started_at: str
    finished_at: str


@dataclass(frozen=True, slots=True)
class PracticeHistoryPage:
    page: int
    page_size: int
    total: int
    entries: tuple[PracticeHistoryEntry, ...]


class PracticeController:
    """Synchronous Solo Practice request helpers called from the UI executor."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self._event_lock = Lock()
        self._events: list[DecodedMessage] = []
        self._observing = hasattr(session, "add_event_observer")
        if self._observing:
            session.add_event_observer(self._on_session_event)

    def close(self) -> None:
        """Unsubscribe this controller from ClientSession push events."""
        if self._observing and hasattr(self._session, "remove_event_observer"):
            self._session.remove_event_observer(self._on_session_event)

    def start(self, difficulty: Difficulty, *, with_ghost: bool = True) -> PracticeStarted:
        data = self._request(
            ClientCommand.PRACTICE_START,
            {"difficulty": difficulty.value, "with_ghost": with_ghost},
        )
        return PracticeStarted(
            practice_id=data["practice_id"],
            difficulty=Difficulty(data["difficulty"]),
            state=data["state"],
        )

    def finish(self, practice_id: str, content: str) -> PracticeFinishResult:
        data = self._request(
            ClientCommand.PRACTICE_FINISH,
            {"practice_id": practice_id, "content": content},
        )
        return PracticeFinishResult(
            practice_id=data["practice_id"],
            status=data["status"],
            wpm=float(data["wpm"]),
            accuracy=float(data["accuracy"]),
            correct_chars=int(data["correct_chars"]),
            total_chars=int(data["total_chars"]),
            duration_ms=int(data["duration_ms"]),
            saved=bool(data.get("saved", False)),
            mistakes=parse_char_mistakes(data.get("mistakes")),
        )

    def cancel(self, practice_id: str) -> None:
        self._request(ClientCommand.PRACTICE_CANCEL, {"practice_id": practice_id})

    def get_history(self, *, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> PracticeHistoryPage:
        data = self._request(
            ClientCommand.GET_PRACTICE_HISTORY,
            {"page": page, "page_size": page_size},
        )
        entries = tuple(
            PracticeHistoryEntry(
                practice_id=row["practice_id"],
                title=row["title"],
                difficulty=Difficulty(row["difficulty"]),
                total_chars=int(row["total_chars"]),
                correct_chars=int(row["correct_chars"]),
                wpm=float(row["wpm"]),
                accuracy=float(row["accuracy"]),
                duration_ms=int(row["duration_ms"]),
                started_at=row["started_at"],
                finished_at=row["finished_at"],
            )
            for row in data["entries"]
        )
        return PracticeHistoryPage(
            page=data["page"],
            page_size=data["page_size"],
            total=data["total"],
            entries=entries,
        )

    def poll_events(self) -> tuple[DecodedMessage, ...]:
        """Drain buffered and newly arrived PRACTICE_* server events."""
        if self._session.is_ready:
            batch = self._session.poll()
            if batch.disconnected:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
            if not self._observing:
                self._capture_events(batch.items)
        with self._event_lock:
            events = tuple(self._events)
            self._events.clear()
        return events

    def clear_events(self) -> None:
        with self._event_lock:
            self._events.clear()

    def _on_session_event(self, message: DecodedMessage) -> None:
        self._capture_events((message,))

    def _capture_events(self, items: tuple[object, ...]) -> None:
        with self._event_lock:
            for item in items:
                if isinstance(item, DecodedMessage) and item.command in _PRACTICE_EVENTS:
                    self._events.append(item)

    def _request(self, command: ClientCommand, payload: dict[str, object]) -> dict[str, object]:
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(command, payload)
        except ValidationError:
            raise PracticeError("Tham số luyện tập không hợp lệ.") from None
        except RuntimeError as error:
            if not self._session.is_ready:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.") from None
            if isinstance(error, RequestSubmissionError):
                raise PracticeError("Chưa gửi được yêu cầu. Vui lòng thử lại.") from None
            raise

        while True:
            batch = self._session.poll()
            if not self._observing:
                self._capture_events(batch.items)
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
            raise ConnectionError("Máy chủ chưa phản hồi thao tác luyện tập. Hãy kết nối lại.")
        response = result.response
        if result.status is RequestStatus.ERR and response is not None:
            code = response.error_code
            message = _PRACTICE_ERRORS.get(code, "Máy chủ từ chối yêu cầu.")
            raise PracticeError(f"{message} (VTRP {code})", code=code)
        if result.succeeded and response is not None:
            data = response.payload.get("data")
            if isinstance(data, dict):
                return data
        self._session.close()
        raise ConnectionError("Phản hồi của máy chủ không hợp lệ. Hãy kết nối lại.")
