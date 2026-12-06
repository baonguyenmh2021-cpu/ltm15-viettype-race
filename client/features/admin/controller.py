"""Client controller for Admin Portal (texts, accounts, system stats)."""

from dataclasses import dataclass
import time

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand
from common.enums import Difficulty, Role
from common.error_codes import ErrorCode
from common.validators import DEFAULT_PAGE_SIZE, ValidationError


_ADMIN_ERRORS = {
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.FORBIDDEN: "Không có quyền thao tác này (hoặc không thể khóa tài khoản ADMIN / chính mình).",
    ErrorCode.FEATURE_DISABLED: "Máy chủ chưa bật cơ sở dữ liệu cho chức năng quản trị.",
    ErrorCode.DATABASE_UNAVAILABLE: "Cơ sở dữ liệu hiện không khả dụng.",
    ErrorCode.PERSISTENCE_FAILED: "Không thể lưu thay đổi vào cơ sở dữ liệu.",
    ErrorCode.TEXT_NOT_FOUND: "Không tìm thấy văn bản yêu cầu.",
    ErrorCode.INVALID_TEXT_CONTENT: "Nội dung văn bản không hợp lệ.",
    ErrorCode.INVALID_TEXT_LENGTH: "Độ dài văn bản không khớp với giới hạn của độ khó đã chọn.",
    ErrorCode.TEXT_VERSION_CONFLICT: "Văn bản đã có phiên bản mới hơn. Vui lòng tải lại.",
    ErrorCode.FILE_STORAGE_ERROR: "Lỗi đọc/ghi tệp văn bản trên máy chủ.",
    ErrorCode.CHECKSUM_MISMATCH: "Mã kiểm tra tệp văn bản không khớp.",
    ErrorCode.ACCOUNT_NOT_FOUND: "Không tìm thấy tài khoản yêu cầu.",
    ErrorCode.INVALID_ARGUMENT: "Thông tin nhập vào chưa hợp lệ.",
}


class AdminError(RuntimeError):
    """Expected error returned by Admin portal commands."""

    def __init__(self, message: str, *, code: ErrorCode | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ManagedTextSummary:
    text_id: str
    version: int
    text_version_id: str
    title: str
    difficulty: Difficulty
    char_count: int
    status: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ManagedTextDetail(ManagedTextSummary):
    content: str


@dataclass(frozen=True, slots=True)
class ManagedTextPage:
    page: int
    page_size: int
    total: int
    entries: tuple[ManagedTextSummary, ...]


@dataclass(frozen=True, slots=True)
class ManagedAccountSummary:
    player_id: int
    username: str
    display_name: str
    role: Role
    status: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ManagedAccountPage:
    page: int
    page_size: int
    total: int
    entries: tuple[ManagedAccountSummary, ...]


@dataclass(frozen=True, slots=True)
class SystemStats:
    section: str
    business: dict[str, int] | None
    network: dict[str, int] | None


def _parse_text_summary(row: dict[str, object]) -> ManagedTextSummary:
    return ManagedTextSummary(
        text_id=row["text_id"],
        version=int(row["version"]),
        text_version_id=row["text_version_id"],
        title=row["title"],
        difficulty=Difficulty(row["difficulty"]),
        char_count=int(row["char_count"]),
        status=row["status"],
        created_at=row["created_at"],
    )


class AdminController:
    """Synchronous request helpers for the Admin Dashboard UI."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session

    def list_texts(
        self,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        difficulty: Difficulty | None = None,
        status: str | None = None,
    ) -> ManagedTextPage:
        payload: dict[str, object] = {"page": page, "page_size": page_size}
        if difficulty is not None:
            payload["difficulty"] = difficulty.value
        if status is not None:
            payload["status"] = status
        data = self._request(ClientCommand.LIST_TEXTS, payload)
        entries = tuple(_parse_text_summary(row) for row in data["entries"])
        return ManagedTextPage(
            page=data["page"],
            page_size=data["page_size"],
            total=data["total"],
            entries=entries,
        )

    def get_text(self, text_id: str, version: int) -> ManagedTextDetail:
        data = self._request(ClientCommand.GET_TEXT, {"text_id": text_id, "version": version})
        return ManagedTextDetail(
            text_id=data["text_id"],
            version=int(data["version"]),
            text_version_id=data["text_version_id"],
            title=data["title"],
            difficulty=Difficulty(data["difficulty"]),
            char_count=int(data["char_count"]),
            status=data["status"],
            created_at=data["created_at"],
            content=data["content"],
        )

    def add_text(self, *, title: str, content: str, difficulty: Difficulty) -> ManagedTextSummary:
        data = self._request(
            ClientCommand.ADD_TEXT,
            {"title": title.strip(), "content": content.strip(), "difficulty": difficulty.value},
        )
        return _parse_text_summary(data)

    def update_text(
        self,
        *,
        text_id: str,
        expected_version: int,
        title: str,
        content: str,
        difficulty: Difficulty,
    ) -> ManagedTextSummary:
        data = self._request(
            ClientCommand.UPDATE_TEXT,
            {
                "text_id": text_id,
                "expected_version": expected_version,
                "title": title.strip(),
                "content": content.strip(),
                "difficulty": difficulty.value,
            },
        )
        return _parse_text_summary(data)

    def set_text_status(self, *, text_id: str, status: str) -> ManagedTextSummary:
        data = self._request(ClientCommand.SET_TEXT_STATUS, {"text_id": text_id, "status": status})
        return _parse_text_summary(data)

    def list_accounts(self, *, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> ManagedAccountPage:
        data = self._request(ClientCommand.LIST_ACCOUNTS, {"page": page, "page_size": page_size})
        entries = tuple(
            ManagedAccountSummary(
                player_id=int(row["player_id"]),
                username=row["username"],
                display_name=row["display_name"],
                role=Role(row["role"]),
                status=row["status"],
                created_at=row["created_at"],
            )
            for row in data["entries"]
        )
        return ManagedAccountPage(
            page=data["page"],
            page_size=data["page_size"],
            total=data["total"],
            entries=entries,
        )

    def set_account_status(self, *, player_id: int, status: str) -> ManagedAccountSummary:
        data = self._request(
            ClientCommand.SET_ACCOUNT_STATUS,
            {"player_id": player_id, "status": status},
        )
        return ManagedAccountSummary(
            player_id=int(data["player_id"]),
            username=data["username"],
            display_name=data["display_name"],
            role=Role(data["role"]),
            status=data["status"],
            created_at=data["created_at"],
        )

    def get_stats(self, *, section: str = "ALL") -> SystemStats:
        data = self._request(ClientCommand.GET_STATS, {"section": section})
        return SystemStats(
            section=data["section"],
            business=data.get("business"),
            network=data.get("network"),
        )

    def _request(self, command: ClientCommand, payload: dict[str, object]) -> dict[str, object]:
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(command, payload)
        except ValidationError:
            raise AdminError("Tham số quản trị không hợp lệ.") from None
        except RuntimeError as error:
            if not self._session.is_ready:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.") from None
            if isinstance(error, RequestSubmissionError):
                raise AdminError("Chưa gửi được yêu cầu. Vui lòng thử lại.") from None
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
            raise ConnectionError("Máy chủ chưa phản hồi lệnh quản trị. Hãy kết nối lại.")
        response = result.response
        if result.status is RequestStatus.ERR and response is not None:
            code = response.error_code
            message = _ADMIN_ERRORS.get(code, "Máy chủ từ chối yêu cầu quản trị.")
            raise AdminError(f"{message} (VTRP {code})", code=code)
        if result.succeeded and response is not None:
            data = response.payload.get("data")
            if isinstance(data, dict):
                return data
        self._session.close()
        raise ConnectionError("Phản hồi quản trị không hợp lệ. Hãy kết nối lại.")
