"""Tkinter lobby screen backed by the server's room list."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.auth.controller import AuthError
from client.features.lobby.controller import LobbyController, LobbyError, RoomPage
from client.ui.theme import BORDER, ERROR, MUTED, SURFACE, TEXT
from common.enums import Difficulty, RoomState, RoomType
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)
_ROOM_TYPES = {RoomType.PUBLIC: "Công khai", RoomType.PRIVATE: "Riêng tư"}
_DIFFICULTIES = {Difficulty.EASY: "Dễ", Difficulty.MEDIUM: "Vừa", Difficulty.HARD: "Khó"}
_STATES = {
    RoomState.WAITING: "Đang chờ",
    RoomState.COUNTDOWN: "Đếm ngược",
    RoomState.RACING: "Đang đua",
    RoomState.FINISHED: "Đã kết thúc",
}
_DIFFICULTY_OPTIONS = {"Tất cả": None, **{label: level for level, label in _DIFFICULTIES.items()}}


class LobbyView(tk.Frame):
    def __init__(
        self, parent: tk.Tk, controller: LobbyController, *, display_name: str, font_family: str,
        submit: Callable, logout: Callable[[], None], on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
    ) -> None:
        super().__init__(parent, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        self._controller = controller
        self._family = font_family
        self._submit = submit
        self._logout = logout
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False
        self._page: RoomPage | None = None
        self._search = ""
        self._difficulty: Difficulty | None = None
        self.search = tk.StringVar(self)
        self.difficulty = tk.StringVar(self, value="Tất cả")
        self.message = tk.StringVar(self)
        self.page_label = tk.StringVar(self)
        self._build(display_name)
        self.set_busy(False)

    def _label(self, parent: tk.Frame, text: str = "", *, title: bool = False, **options) -> tk.Label:
        return tk.Label(parent, text=text, bg=SURFACE, fg=TEXT if title else MUTED, anchor="w",
                        font=(self._family, 22, "bold") if title else (self._family, 10), **options)

    def _build(self, display_name: str) -> None:
        content = tk.Frame(self, bg=SURFACE)
        content.pack(fill="both", expand=True, padx=24, pady=20)
        header = tk.Frame(content, bg=SURFACE)
        header.pack(fill="x")
        heading = tk.Frame(header, bg=SURFACE)
        heading.pack(side="left", fill="x", expand=True)
        self._label(heading, "Sảnh chờ", title=True).pack(fill="x")
        self._label(heading, display_name).pack(fill="x")
        self.logout_button = ttk.Button(header, text="Đăng xuất", style="Secondary.TButton",
                                        command=self._sign_out)
        self.logout_button.pack(side="right", padx=(8, 0))
        self.leave_button = ttk.Button(header, text="Đổi máy chủ", style="Secondary.TButton",
                                       command=lambda: self._on_leave("Đã ngắt kết nối", False))
        self.leave_button.pack(side="right")

        filters = tk.Frame(content, bg=SURFACE)
        filters.pack(fill="x", pady=(18, 10))
        self._label(filters, "Tên phòng").pack(side="left")
        self.search_entry = ttk.Entry(filters, textvariable=self.search, style="Endpoint.TEntry")
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(8, 16))
        self.search_entry.bind("<Return>", lambda _: self.refresh())
        self._label(filters, "Độ khó").pack(side="left")
        self.difficulty_picker = ttk.Combobox(
            filters, textvariable=self.difficulty, values=tuple(_DIFFICULTY_OPTIONS), width=10,
        )
        self.difficulty_picker.pack(side="left", padx=(8, 12))
        self.difficulty_picker.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.refresh_button = ttk.Button(filters, text="Làm mới", style="Connect.TButton",
                                         command=self.refresh)
        self.refresh_button.pack(side="right")

        table = tk.Frame(content, bg=SURFACE)
        table.pack(fill="both", expand=True)
        columns = (
            ("name", "Tên phòng", 230), ("type", "Loại phòng", 100),
            ("difficulty", "Độ khó", 80), ("state", "Trạng thái", 104),
            ("players", "Người chơi", 84),
        )
        self.room_list = ttk.Treeview(table, columns=[column[0] for column in columns],
                                     show="headings", style="Servers.Treeview", selectmode="browse")
        for key, label, width in columns:
            self.room_list.heading(key, text=label, anchor="w")
            self.room_list.column(key, width=width, minwidth=width, stretch=key == "name")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.room_list.yview)
        scrollbar.pack(side="right", fill="y")
        self.room_list.configure(yscrollcommand=scrollbar.set)
        self.room_list.pack(side="left", fill="both", expand=True)

        footer = tk.Frame(content, bg=SURFACE)
        footer.pack(fill="x", pady=(10, 0))
        self._feedback = self._label(footer, textvariable=self.message)
        self._feedback.pack(side="left")
        self.next_button = ttk.Button(footer, text="Trang sau", style="Secondary.TButton",
                                      command=lambda: self._move(1))
        self.next_button.pack(side="right")
        self.previous_button = ttk.Button(footer, text="Trang trước", style="Secondary.TButton",
                                          command=lambda: self._move(-1))
        self.previous_button.pack(side="right", padx=(8, 6))
        self._label(footer, textvariable=self.page_label).pack(side="right")

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in (self.search_entry, self.refresh_button, self.logout_button, self.leave_button):
            control.configure(state="disabled" if busy else "normal")
        self.difficulty_picker.configure(state="disabled" if busy else "readonly")
        page = self._page
        can_go_back = not busy and page is not None and page.page > 1
        can_go_forward = not busy and page is not None and page.page * page.page_size < page.total
        self.previous_button.configure(state="normal" if can_go_back else "disabled")
        self.next_button.configure(state="normal" if can_go_forward else "disabled")

    def refresh(self) -> None:
        self._load(1, self.search.get().strip(), _DIFFICULTY_OPTIONS[self.difficulty.get()])

    def _move(self, offset: int) -> None:
        if self._page is not None:
            self._load(self._page.page + offset, self._search, self._difficulty)

    def _load(self, page: int, search: str, difficulty: Difficulty | None) -> None:
        if self._busy:
            return
        self._set_message("Đang tải danh sách phòng…")
        controller = self._controller

        def display(result: RoomPage) -> None:
            self._page, self._search, self._difficulty = result, search, difficulty
            self.room_list.delete(*self.room_list.get_children())
            for room in result.rooms:
                self.room_list.insert("", "end", values=(
                    room.room_name, _ROOM_TYPES[room.room_type], _DIFFICULTIES[room.difficulty],
                    _STATES[room.state], f"{room.player_count}/{room.capacity}",
                ))
            self.page_label.set(f"Trang {result.page} · {result.total} phòng")
            message = ""
            if not result.rooms:
                if result.total:
                    message = "Trang này không còn phòng. Hãy làm mới danh sách."
                elif search or difficulty is not None:
                    message = "Không tìm thấy phòng phù hợp."
                else:
                    message = "Chưa có phòng."
            self._set_message(message)

        self._submit(lambda: controller.list_rooms(page=page, search=search, difficulty=difficulty),
                     display, on_error=self._failure)

    def _sign_out(self) -> None:
        if not self._busy:
            self._set_message("Đang đăng xuất…")
            self._submit(self._logout, lambda _: self._on_login_screen("Đã đăng xuất."),
                         on_error=self._failure)

    def _set_message(self, message: str, color: str = MUTED) -> None:
        self.message.set(message)
        self._feedback.configure(fg=color)

    def _failure(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._on_leave(str(error), True)
        elif isinstance(error, LobbyError) and error.code == ErrorCode.UNAUTHENTICATED:
            self._on_login_screen(str(error))
        elif isinstance(error, (LobbyError, AuthError)):
            self._set_message(str(error), ERROR)
        else:
            LOGGER.error("Lobby action failed: %s", type(error).__name__)
            self._set_message("Không hoàn tất được thao tác tại sảnh chờ.", ERROR)
