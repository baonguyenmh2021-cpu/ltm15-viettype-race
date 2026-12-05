"""Authentication requests over the client's existing VTRP session."""

import time
from dataclasses import dataclass, field
from typing import NoReturn

from client.network.client_session import ClientSession, RequestSubmissionError
from client.network.request_tracker import RequestResult, RequestStatus
from common.commands import ClientCommand
from common.enums import Role
from common.error_codes import ErrorCode
from common.validators import ValidationError, is_identifier


AUTH_TIMEOUT_SECONDS = 10.0
AUTH_POLL_SECONDS = 0.02
_INPUT_ERRORS = {
    "username": "Tên đăng nhập phải hợp lệ và dài tối đa 24 ký tự.",
    "password": "Nhập mật khẩu từ 1 đến 128 ký tự.",
    "display_name": "Nhập tên hiển thị từ 1 đến 50 ký tự.",
    "nickname": "Nhập biệt danh từ 1 đến 24 ký tự.",
}
_SERVER_ERRORS = {
    ErrorCode.INVALID_ARGUMENT: "Kiểm tra lại thông tin đã nhập.",
    ErrorCode.INVALID_CREDENTIALS: "Tên đăng nhập hoặc mật khẩu không đúng.",
    ErrorCode.INVALID_PASSWORD: "Mật khẩu không hợp lệ.",
    ErrorCode.USERNAME_EXISTS: "Tên đăng nhập đã được sử dụng.",
    ErrorCode.NICKNAME_EXISTS: "Biệt danh đã được sử dụng.",
    ErrorCode.ALREADY_LOGGED_IN: "Tài khoản đang đăng nhập ở nơi khác.",
    ErrorCode.ACCOUNT_LOCKED: "Tài khoản đã bị khóa.",
    ErrorCode.INVALID_STATE: "Thao tác chưa thực hiện được ở trạng thái hiện tại.",
    ErrorCode.UNAUTHENTICATED: "Phiên đăng nhập đã kết thúc.",
    ErrorCode.FEATURE_DISABLED: "Máy chủ chưa bật chức năng này.",
    ErrorCode.DATABASE_UNAVAILABLE: "Máy chủ chưa kết nối được cơ sở dữ liệu.",
    ErrorCode.PERSISTENCE_FAILED: "Máy chủ chưa lưu được dữ liệu.",
    ErrorCode.SERVER_FULL: "Máy chủ đang bận. Vui lòng thử lại.",
}


class AuthError(ValueError):
    """An input or server rejection that can be shown in the current form."""


@dataclass(frozen=True, slots=True)
class AuthIdentity:
    display_name: str
    role: Role
    session_id: str = field(repr=False)
    player_id: int | None = None


class AuthController:
    """Send one authentication request at a time on the connection worker."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session

    def enter_guest(self, nickname: str) -> AuthIdentity:
        data = self._request(ClientCommand.GUEST, {"nickname": nickname.strip()})
        return self._identity(data, (Role.GUEST,))

    def login(self, username: str, password: str) -> AuthIdentity:
        data = self._request(ClientCommand.LOGIN, {"username": username.strip(), "password": password})
        return self._identity(data, (Role.PLAYER, Role.ADMIN))

    def register(self, username: str, display_name: str, password: str) -> int:
        data = self._request(ClientCommand.REGISTER, {
            "username": username.strip(),
            "display_name": display_name.strip(),
            "password": password,
        })
        player_id = data.get("player_id")
        if type(player_id) is not int or player_id <= 0:
            self._invalid_reply()
        return player_id

    def logout(self) -> None:
        self._request(ClientCommand.LOGOUT, {})

    def _identity(self, data: dict[str, object], expected_roles: tuple[Role, ...]) -> AuthIdentity:
        display_name = data.get("display_name")
        session_id = data.get("session_id")
        player_id = data.get("player_id")
        role = data.get("role")
        if not isinstance(display_name, str) or not display_name.strip() or not is_identifier(session_id):
            self._invalid_reply()
        if role not in expected_roles:
            self._invalid_reply()
        if role == Role.GUEST:
            if player_id is not None:
                self._invalid_reply()
        elif type(player_id) is not int or player_id <= 0:
            self._invalid_reply()
        return AuthIdentity(display_name, Role(role), session_id, player_id)

    def _request(self, command: ClientCommand, payload: dict[str, object]) -> dict[str, object]:
        if not self._session.is_ready:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        try:
            request = self._session.send_request(command, payload, timeout=AUTH_TIMEOUT_SECONDS)
        except ValidationError as error:
            raise AuthError(_INPUT_ERRORS.get(error.field, "Thông tin đã nhập chưa hợp lệ.")) from None
        except RuntimeError as error:
            if not self._session.is_ready:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.") from None
            if isinstance(error, RequestSubmissionError):
                raise AuthError("Chưa gửi được yêu cầu. Vui lòng thử lại.") from None
            raise

        while True:
            batch = self._session.poll()
            for item in batch.items:
                if isinstance(item, RequestResult) and item.request == request:
                    return self._read_result(item)
            if batch.disconnected:
                raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
            remaining = request.deadline - time.monotonic()
            if remaining <= 0:
                self._timeout()
            time.sleep(min(AUTH_POLL_SECONDS, remaining))

    def _read_result(self, result: RequestResult) -> dict[str, object]:
        if result.status is RequestStatus.TIMEOUT:
            self._timeout()
        if result.status is RequestStatus.CANCELLED:
            raise ConnectionError("Kết nối với máy chủ đã bị ngắt.")
        if result.status is RequestStatus.ERR and result.response is not None:
            code = result.response.error_code
            message = _SERVER_ERRORS.get(code, "Máy chủ từ chối yêu cầu.")
            raise AuthError(f"{message} (VTRP {code})" if code is not None else message)
        if result.succeeded and result.response is not None:
            data = result.response.payload.get("data")
            if isinstance(data, dict):
                return data
        self._invalid_reply()

    def _timeout(self) -> NoReturn:
        # A late reply may have changed server-side authentication state.
        self._session.close()
        raise ConnectionError("Máy chủ chưa phản hồi. Kết nối lại trước khi thử tiếp.")

    def _invalid_reply(self) -> NoReturn:
        self._session.close()
        raise ConnectionError("Phản hồi xác thực không hợp lệ. Hãy kết nối lại.")
