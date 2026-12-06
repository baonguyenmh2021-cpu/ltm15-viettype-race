"""Client controller for weekly leaderboard, personal records, history, and profile."""

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand
from common.enums import Difficulty, ParticipantState, Role
from common.error_codes import ErrorCode
from common.validators import DEFAULT_PAGE_SIZE, ValidationError


_VIETNAM_TZ = timezone(timedelta(hours=7))

_RANKING_ERRORS = {
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.FORBIDDEN: "Chỉ tài khoản Player mới sử dụng được chức năng này.",
    ErrorCode.FEATURE_DISABLED: "Máy chủ chưa bật lưu trữ dữ liệu cho chức năng này.",
    ErrorCode.DATABASE_UNAVAILABLE: "Cơ sở dữ liệu hiện không khả dụng.",
    ErrorCode.PERSISTENCE_FAILED: "Máy chủ chưa lưu được thay đổi.",
    ErrorCode.RESULT_NOT_FOUND: "Không tìm thấy chi tiết trận đấu.",
    ErrorCode.ACCOUNT_NOT_FOUND: "Không tìm thấy thông tin tài khoản.",
    ErrorCode.INVALID_DATE_RANGE: "Khoảng thời gian yêu cầu không hợp lệ.",
    ErrorCode.INVALID_PAGINATION: "Số trang yêu cầu không hợp lệ.",
    ErrorCode.INVALID_ARGUMENT: "Thông tin nhập vào chưa hợp lệ.",
    ErrorCode.INVALID_STATE: "Không thể cập nhật hồ sơ khi đang ở trong phòng.",
    ErrorCode.INVALID_CREDENTIALS: "Mật khẩu hiện tại không đúng.",
    ErrorCode.INVALID_PASSWORD: "Mật khẩu mới không hợp lệ hoặc trùng mật khẩu hiện tại.",
    ErrorCode.ACCOUNT_LOCKED: "Tài khoản đang bị khóa.",
}


class RankingError(RuntimeError):
    """Expected error returned while querying ranking, history, or profile."""

    def __init__(self, message: str, *, code: ErrorCode | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class LeaderboardEntry:
    rank: int
    player_id: int
    display_name: str
    race_id: str
    wpm: float
    accuracy: float


@dataclass(frozen=True, slots=True)
class LeaderboardPage:
    week_start: str
    week_end_exclusive: str
    page: int
    page_size: int
    total: int
    entries: tuple[LeaderboardEntry, ...]


@dataclass(frozen=True, slots=True)
class PersonalRecordItem:
    race_id: str
    difficulty: Difficulty
    title: str
    wpm: float
    accuracy: float
    duration_ms: int
    finished_at: str


@dataclass(frozen=True, slots=True)
class PersonalRecordsSummary:
    best_wpm: PersonalRecordItem | None
    records_by_difficulty: dict[Difficulty, PersonalRecordItem | None]


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    race_id: str
    title: str
    difficulty: Difficulty
    status: ParticipantState
    rank: int | None
    wpm: float | None
    accuracy: float | None
    duration_ms: int | None
    ended_at: str
    dnf_reason: str | None


@dataclass(frozen=True, slots=True)
class HistoryPage:
    page: int
    page_size: int
    total: int
    entries: tuple[HistoryEntry, ...]


@dataclass(frozen=True, slots=True)
class RaceDetail:
    race_id: str
    text_version_id: str
    title: str
    difficulty: Difficulty
    total_chars: int
    participant_count: int
    started_at: str
    ended_at: str
    end_reason: str
    status: ParticipantState
    rank: int | None
    correct_chars: int | None
    wpm: float | None
    accuracy: float | None
    duration_ms: int | None
    finished_at: str | None
    dnf_reason: str | None


@dataclass(frozen=True, slots=True)
class PlayerProfile:
    player_id: int
    username: str
    display_name: str
    role: Role


@dataclass(frozen=True, slots=True)
class DailyPerformancePoint:
    date: str
    races: int
    completed: int
    avg_wpm: float | None
    avg_accuracy: float | None


@dataclass(frozen=True, slots=True)
class PerformanceSummary:
    from_date: str
    to_date: str
    total_races: int
    completed_races: int
    dnf_races: int
    avg_wpm: float | None
    best_wpm: float | None
    avg_accuracy: float | None
    daily_series: tuple[DailyPerformancePoint, ...]


def recent_vietnam_weeks(count: int = 6, *, now: datetime | None = None) -> tuple[tuple[str, str], ...]:
    """Return (week_start_iso, display_label) for recent Monday-Sunday weeks (UTC+7)."""
    current = (now or datetime.now(_VIETNAM_TZ)).astimezone(_VIETNAM_TZ).date()
    monday = current - timedelta(days=current.weekday())
    weeks: list[tuple[str, str]] = []
    for offset in range(count):
        start = monday - timedelta(days=7 * offset)
        end = start + timedelta(days=6)
        suffix = " (Tuần này)" if offset == 0 else ""
        label = f"{start.strftime('%d/%m')} – {end.strftime('%d/%m/%Y')}{suffix}"
        weeks.append((start.isoformat(), label))
    return tuple(weeks)


class RankingController:
    """Synchronous request helpers called on the UI background executor."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session

    def get_leaderboard(
        self, *, week_start: str, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
    ) -> LeaderboardPage:
        data = self._request(
            ClientCommand.GET_LEADERBOARD,
            {"week_start": week_start, "page": page, "page_size": page_size},
        )
        entries = tuple(
            LeaderboardEntry(
                rank=row["rank"],
                player_id=row["player_id"],
                display_name=row["display_name"],
                race_id=row["race_id"],
                wpm=float(row["wpm"]),
                accuracy=float(row["accuracy"]),
            )
            for row in data["entries"]
        )
        return LeaderboardPage(
            week_start=data["week_start"],
            week_end_exclusive=data["week_end_exclusive"],
            page=data["page"],
            page_size=data["page_size"],
            total=data["total"],
            entries=entries,
        )

    def get_records(self, *, difficulty: Difficulty | None = None) -> PersonalRecordsSummary:
        payload: dict[str, object] = {}
        if difficulty is not None:
            payload["difficulty"] = difficulty.value
        data = self._request(ClientCommand.GET_RECORDS, payload)
        best = _parse_record(data.get("best_wpm"))
        raw_by_diff = data.get("records_by_difficulty", {})
        by_diff = {
            level: _parse_record(raw_by_diff.get(level.value))
            for level in Difficulty
        }
        return PersonalRecordsSummary(best_wpm=best, records_by_difficulty=by_diff)

    def get_history(
        self, *, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE, status: ParticipantState | None = None,
    ) -> HistoryPage:
        payload: dict[str, object] = {"page": page, "page_size": page_size}
        if status is not None:
            payload["status"] = status.value
        data = self._request(ClientCommand.GET_HISTORY, payload)
        entries = tuple(
            HistoryEntry(
                race_id=row["race_id"],
                title=row["title"],
                difficulty=Difficulty(row["difficulty"]),
                status=ParticipantState(row["status"]),
                rank=row["rank"],
                wpm=float(row["wpm"]) if row["wpm"] is not None else None,
                accuracy=float(row["accuracy"]) if row["accuracy"] is not None else None,
                duration_ms=row["duration_ms"],
                ended_at=row["ended_at"],
                dnf_reason=row.get("dnf_reason"),
            )
            for row in data["entries"]
        )
        return HistoryPage(
            page=data["page"],
            page_size=data["page_size"],
            total=data["total"],
            entries=entries,
        )

    def get_race_detail(self, race_id: str) -> RaceDetail:
        data = self._request(ClientCommand.GET_RACE_DETAIL, {"race_id": race_id})
        return RaceDetail(
            race_id=data["race_id"],
            text_version_id=data["text_version_id"],
            title=data["title"],
            difficulty=Difficulty(data["difficulty"]),
            total_chars=data["total_chars"],
            participant_count=data["participant_count"],
            started_at=data["started_at"],
            ended_at=data["ended_at"],
            end_reason=data["end_reason"],
            status=ParticipantState(data["status"]),
            rank=data["rank"],
            correct_chars=data["correct_chars"],
            wpm=float(data["wpm"]) if data["wpm"] is not None else None,
            accuracy=float(data["accuracy"]) if data["accuracy"] is not None else None,
            duration_ms=data["duration_ms"],
            finished_at=data.get("finished_at"),
            dnf_reason=data.get("dnf_reason"),
        )

    def get_profile(self) -> PlayerProfile:
        data = self._request(ClientCommand.GET_PROFILE, {})
        return _parse_profile(data)

    def get_performance(self, *, from_date: str, to_date: str) -> PerformanceSummary:
        data = self._request(
            ClientCommand.GET_PERFORMANCE,
            {"from_date": from_date, "to_date": to_date},
        )
        series = tuple(
            DailyPerformancePoint(
                date=row["date"],
                races=int(row["races"]),
                completed=int(row["completed"]),
                avg_wpm=float(row["avg_wpm"]) if row["avg_wpm"] is not None else None,
                avg_accuracy=float(row["avg_accuracy"]) if row["avg_accuracy"] is not None else None,
            )
            for row in data["daily_series"]
        )
        return PerformanceSummary(
            from_date=data["from_date"],
            to_date=data["to_date"],
            total_races=int(data["total_races"]),
            completed_races=int(data["completed_races"]),
            dnf_races=int(data["dnf_races"]),
            avg_wpm=float(data["avg_wpm"]) if data["avg_wpm"] is not None else None,
            best_wpm=float(data["best_wpm"]) if data["best_wpm"] is not None else None,
            avg_accuracy=float(data["avg_accuracy"]) if data["avg_accuracy"] is not None else None,
            daily_series=series,
        )

    def update_profile(self, display_name: str) -> PlayerProfile:
        cleaned = display_name.strip()
        if not cleaned or len(cleaned) > 50:
            raise RankingError("Tên hiển thị phải từ 1 đến 50 ký tự.")
        data = self._request(ClientCommand.UPDATE_PROFILE, {"display_name": cleaned})
        return _parse_profile(data)

    def change_password(self, current_password: str, new_password: str) -> None:
        if not current_password or not new_password:
            raise RankingError("Vui lòng nhập đầy đủ mật khẩu hiện tại và mật khẩu mới.")
        if current_password == new_password:
            raise RankingError("Mật khẩu mới phải khác mật khẩu hiện tại.")
        self._request(
            ClientCommand.CHANGE_PASSWORD,
            {"current_password": current_password, "new_password": new_password},
        )

    def _request(self, command: ClientCommand, payload: dict[str, object]) -> dict[str, object]:
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(command, payload)
        except ValidationError:
            raise RankingError("Tham số truy vấn không hợp lệ.") from None
        except RuntimeError as error:
            if not self._session.is_ready:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.") from None
            if isinstance(error, RequestSubmissionError):
                raise RankingError("Chưa gửi được yêu cầu. Vui lòng thử lại.") from None
            raise

        while True:
            batch = self._session.poll()
            if batch.disconnected:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
            for item in batch.items:
                if isinstance(item, RequestResult) and item.request == request:
                    return self._read_result(item)
            time.sleep(0.02)

    def _read_result(self, result: RequestResult) -> dict[str, object]:
        if result.status is RequestStatus.CANCELLED:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        if result.status is RequestStatus.TIMEOUT:
            self._session.close()
            raise ConnectionError("Máy chủ chưa phản hồi truy vấn. Hãy kết nối lại.")
        response = result.response
        if result.status is RequestStatus.ERR and response is not None:
            code = response.error_code
            message = _RANKING_ERRORS.get(code, "Máy chủ từ chối yêu cầu.")
            raise RankingError(f"{message} (VTRP {code})", code=code)
        if result.succeeded and response is not None:
            data = response.payload.get("data")
            if isinstance(data, dict):
                return data
        self._session.close()
        raise ConnectionError("Phản hồi của máy chủ không hợp lệ. Hãy kết nối lại.")


def _parse_record(row: object) -> PersonalRecordItem | None:
    if row is None or not isinstance(row, dict):
        return None
    return PersonalRecordItem(
        race_id=row["race_id"],
        difficulty=Difficulty(row["difficulty"]),
        title=row["title"],
        wpm=float(row["wpm"]),
        accuracy=float(row["accuracy"]),
        duration_ms=row["duration_ms"],
        finished_at=row["finished_at"],
    )


def _parse_profile(data: dict[str, object]) -> PlayerProfile:
    return PlayerProfile(
        player_id=data["player_id"],
        username=data["username"],
        display_name=data["display_name"],
        role=Role(data["role"]),
    )
