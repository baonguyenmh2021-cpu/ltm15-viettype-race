"""Account, Guest and registration forms for UI-02 and UI-03."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.auth.controller import AuthController, AuthError, AuthIdentity
from client.ui.theme import ERROR, MUTED, SUCCESS, SURFACE, TEXT
from common.enums import Role


LOGGER = logging.getLogger(__name__)
_ROLE_NAMES = {Role.GUEST: "Khách (Guest)", Role.PLAYER: "Người chơi", Role.ADMIN: "Quản trị viên"}


class AuthView(tk.Frame):
    def __init__(
        self, parent: tk.Frame, controller: AuthController, *, font_family: str,
        submit: Callable, on_leave: Callable[[str, bool], None],
        on_authenticated: Callable[[AuthIdentity], None],
    ) -> None:
        super().__init__(parent, bg=SURFACE)
        self.controller = controller
        self._family = font_family
        self._submit = submit
        self._on_leave = on_leave
        self._on_authenticated = on_authenticated
        self._busy = False
        self._username = ""
        self._controls: list[ttk.Button | ttk.Entry] = []
        self.fields: dict[str, tk.StringVar] = {}
        self.message = tk.StringVar(self)
        self.show_login()

    def _label(self, text: str = "", *, size: int = 11, color: str = TEXT, bold: bool = False,
               **options) -> tk.Label:
        return tk.Label(
            self, text=text, bg=SURFACE, fg=color,
            font=(self._family, size, "bold" if bold else "normal"),
            anchor="w", justify="left", **options,
        )

    def _page(self, title: str, subtitle: str = "") -> None:
        for child in self.winfo_children():
            child.destroy()
        self._controls.clear()
        self.fields.clear()
        self.message.set("")
        self._label(title, size=22, bold=True).pack(fill="x", pady=(0, 4))
        if subtitle:
            hint = self._label(subtitle, color=MUTED)
            hint.pack(fill="x", pady=(0, 12))
            hint.bind("<Configure>", lambda event: hint.configure(wraplength=event.width))

    def _field(self, name: str, label: str, *, initial: str = "", masked: bool = False) -> ttk.Entry:
        self._label(label, size=10, bold=True).pack(fill="x", pady=(7, 3))
        variable = tk.StringVar(self, value=initial)
        self.fields[name] = variable
        entry = ttk.Entry(self, textvariable=variable, font=(self._family, 11),
                          style="Endpoint.TEntry", show="●" if masked else "")
        entry.pack(fill="x")
        entry.bind("<Return>", lambda _: self._action.invoke())
        self._controls.append(entry)
        return entry

    def _button_row(self) -> tk.Frame:
        row = tk.Frame(self, bg=SURFACE)
        row.pack(fill="x", pady=(12, 0))
        return row

    def _button(self, row: tk.Frame, label: str, command: Callable[[], None] | None, *,
                primary: bool = False) -> ttk.Button:
        button = ttk.Button(row, text=label, command=command,
                            style="Connect.TButton" if primary else "Secondary.TButton")
        button.pack(side="left", padx=(0, 8))
        self._controls.append(button)
        return button

    def _feedback_and_leave(self) -> None:
        self._feedback = self._label(textvariable=self.message, size=10, color=MUTED)
        self._feedback.pack(fill="x", pady=(8, 0))
        self._feedback.bind("<Configure>", lambda event: event.widget.configure(wraplength=event.width))
        self._button(self._button_row(), "Đổi máy chủ", lambda: self._on_leave("Đã ngắt kết nối", False))
        self.set_busy(self._busy)

    def _set_message(self, message: str, color: str = MUTED) -> None:
        self.message.set(message)
        self._feedback.configure(fg=color)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in self._controls:
            control.configure(state="disabled" if busy else "normal")

    def show_login(self, *, message: str = "") -> None:
        self._page("Đăng nhập", "Chọn tài khoản hoặc vào với tư cách Guest.")
        tabs = self._button_row()
        self._button(tabs, "Tài khoản", None, primary=True)
        self._button(tabs, "Guest", self.show_guest)
        username = self._field("username", "Tên đăng nhập", initial=self._username)
        password = self._field("password", "Mật khẩu", masked=True)
        actions = self._button_row()
        self._action = self._button(actions, "Đăng nhập", self._login, primary=True)
        self._button(actions, "Đăng ký", self._open_registration)
        self._feedback_and_leave()
        if message:
            self._set_message(message)
        (password if self._username else username).focus_set()

    def show_guest(self) -> None:
        self._page("Vào với tư cách Guest", "Chọn biệt danh hiển thị trong trận đua.")
        tabs = self._button_row()
        self._button(tabs, "Tài khoản", self.show_login)
        self._button(tabs, "Guest", None, primary=True)
        nickname = self._field("nickname", "Biệt danh")
        self._action = self._button(self._button_row(), "Vào với tư cách Guest",
                                    self._enter_guest, primary=True)
        self._feedback_and_leave()
        nickname.focus_set()

    def _open_registration(self) -> None:
        self._username = self.fields["username"].get().strip()
        self.show_register()

    def show_register(self) -> None:
        self._page("Tạo tài khoản")
        username = self._field("username", "Tên đăng nhập", initial=self._username)
        self._field("display_name", "Tên hiển thị")
        self._field("password", "Mật khẩu", masked=True)
        self._field("confirmation", "Xác nhận mật khẩu", masked=True)
        row = self._button_row()
        self._action = self._button(row, "Tạo tài khoản", self._register, primary=True)
        self._button(row, "Quay lại", self.show_login)
        self._feedback_and_leave()
        username.focus_set()

    def _show_identity(self, identity: AuthIdentity) -> None:
        if identity.role in (Role.GUEST, Role.PLAYER, Role.ADMIN):
            self._on_authenticated(identity)
            return
        self._page("Đã xác thực", f"{_ROLE_NAMES[identity.role]} · {identity.display_name}")
        self._action = self._button(self._button_row(), "Đăng xuất", self._logout, primary=True)
        self._feedback_and_leave()
        self._action.focus_set()

    def _login(self) -> None:
        username = self.fields["username"].get()
        password = self.fields["password"].get()
        self._username = username.strip()
        self.fields["password"].set("")
        self._start("Đang đăng nhập…", lambda: self.controller.login(username, password),
                    self._show_identity)

    def _enter_guest(self) -> None:
        nickname = self.fields["nickname"].get()
        self._start("Đang xác nhận biệt danh…", lambda: self.controller.enter_guest(nickname),
                    self._show_identity)

    def _register(self) -> None:
        username = self.fields["username"].get()
        display_name = self.fields["display_name"].get()
        password = self.fields["password"].get()
        if password != self.fields["confirmation"].get():
            self._set_message("Mật khẩu xác nhận không khớp.", ERROR)
            return
        self.fields["password"].set("")
        self.fields["confirmation"].set("")

        def registered(_: int) -> None:
            self._username = username.strip()
            self.show_login()
            self._set_message("Tạo tài khoản thành công. Bạn có thể đăng nhập.", SUCCESS)

        self._start("Đang tạo tài khoản…",
                    lambda: self.controller.register(username, display_name, password), registered)

    def _logout(self) -> None:
        def logged_out(_: None) -> None:
            self.show_login()
            self._set_message("Đã đăng xuất. Kết nối máy chủ vẫn mở.", SUCCESS)

        self._start("Đang đăng xuất…", self.controller.logout, logged_out)

    def _start[T](self, message: str, action: Callable[[], T], success: Callable[[T], None]) -> None:
        if self._busy:
            return
        self._set_message(message)
        self._submit(action, success, on_error=self._failure)

    def _failure(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._on_leave(str(error), True)
        elif isinstance(error, AuthError):
            self._set_message(str(error), ERROR)
        else:
            LOGGER.error("Authentication request failed: %s", type(error).__name__)
            self._set_message("Không hoàn tất được thao tác xác thực.", ERROR)
