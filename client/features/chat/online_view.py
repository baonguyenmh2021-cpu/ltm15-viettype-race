"""Online Players & Private Chat view backed by LIST_ONLINE, ONLINE_UPDATE, and CHAT_PRIVATE."""

import logging
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from tkinter import ttk

from client.features.chat.controller import (
    ChatController, ChatError, OnlineUser, PrivateChatMessage,
)
from client.ui.theme import BACKGROUND, BLUE, BORDER, ERROR, MUTED, SUCCESS, SURFACE, TEXT
from common.enums import ActivityState, Role
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)
_VIETNAM_TZ = timezone(timedelta(hours=7))
_ROLE_LABELS = {Role.PLAYER: "Tài khoản", Role.GUEST: "Khách", Role.ADMIN: "Quản trị"}
_ACTIVITY_LABELS = {
    ActivityState.LOBBY: "Sảnh chờ",
    ActivityState.IN_ROOM: "Trong phòng",
    ActivityState.IN_PRACTICE: "Luyện tập",
    ActivityState.ADMIN_DASHBOARD: "Quản trị",
}


def _short_time(iso_utc: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        return dt.astimezone(_VIETNAM_TZ).strftime("%H:%M")
    except ValueError:
        return "--:--"


class OnlineChatView(tk.Frame):
    """Show active participants and support 1-to-1 private messaging."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: ChatController,
        *,
        identity_id: str,
        font_family: str,
        submit: Callable,
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
    ) -> None:
        super().__init__(parent, bg=BACKGROUND)
        self._controller = controller
        self._identity_id = identity_id
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False

        self._users: dict[str, OnlineUser] = {}
        self._selected_peer_id: str | None = None
        self._threads: dict[str, list[tuple[str, str, str, bool]]] = {}

        self.peer_header_var = tk.StringVar(self, value="Chọn một người chơi bên trái để nhắn tin riêng")
        self.count_var = tk.StringVar(self, value="0 người đang trực tuyến")
        self.draft_var = tk.StringVar(self)
        self.message = tk.StringVar(self)

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=5, uniform="online_cols")
        self.columnconfigure(1, weight=6, uniform="online_cols")
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self, bg=BACKGROUND)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        tk.Label(
            header, text="Trực tuyến & Chat riêng", bg=BACKGROUND, fg=TEXT,
            font=(self._family, 22, "bold"), anchor="w",
        ).pack(side="left", fill="x", expand=True)
        tk.Label(
            header, textvariable=self.count_var, bg=BACKGROUND, fg=MUTED,
            font=(self._family, 10),
        ).pack(side="left", padx=(0, 12))
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        left_card = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        left_card.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        left_body = tk.Frame(left_card, bg=SURFACE)
        left_body.pack(fill="both", expand=True, padx=16, pady=14)

        tk.Label(
            left_body, text="Người chơi đang trực tuyến", bg=SURFACE, fg=TEXT,
            font=(self._family, 12, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 8))

        cols = (
            ("name", "Tên", 150, True),
            ("role", "Loại", 80, False),
            ("activity", "Trạng thái", 95, False),
        )
        table_box = tk.Frame(left_body, bg=SURFACE)
        table_box.pack(fill="both", expand=True)
        self.user_table = ttk.Treeview(
            table_box,
            columns=[c[0] for c in cols],
            show="headings",
            style="Servers.Treeview",
            selectmode="browse",
        )
        for key, label, width, stretch in cols:
            self.user_table.heading(key, text=label, anchor="w")
            self.user_table.column(key, width=width, minwidth=width, stretch=stretch)
        self.user_table.tag_configure("self", foreground=BLUE)
        scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.user_table.yview)
        self.user_table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.user_table.pack(side="left", fill="both", expand=True)
        self.user_table.bind("<<TreeviewSelect>>", self._on_peer_selected)

        right_card = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        right_card.grid(row=1, column=1, sticky="nsew")
        right_body = tk.Frame(right_card, bg=SURFACE)
        right_body.pack(fill="both", expand=True, padx=16, pady=14)

        tk.Label(
            right_body, textvariable=self.peer_header_var, bg=SURFACE, fg=TEXT,
            font=(self._family, 12, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 8))

        input_row = tk.Frame(right_body, bg=SURFACE)
        input_row.pack(side="bottom", fill="x", pady=(8, 0))
        self.chat_entry = ttk.Entry(input_row, textvariable=self.draft_var, style="Endpoint.TEntry")
        self.chat_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.chat_entry.bind("<Return>", lambda _event: self._send_private())
        self.send_button = ttk.Button(
            input_row, text="Gửi", style="Connect.TButton", command=self._send_private,
        )
        self.send_button.pack(side="right")

        log_box = tk.Frame(right_body, bg=BACKGROUND, highlightbackground=BORDER, highlightthickness=1)
        log_box.pack(fill="both", expand=True)
        self.chat_log = tk.Text(
            log_box,
            wrap="word",
            bg=BACKGROUND,
            fg=TEXT,
            font=(self._family, 10),
            relief="flat",
            padx=10,
            pady=8,
            state="disabled",
        )
        log_scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.chat_log.yview)
        self.chat_log.configure(yscrollcommand=log_scroll.set)
        self.chat_log.tag_configure("self", foreground=BLUE)
        self.chat_log.tag_configure("peer", foreground=TEXT)
        self.chat_log.tag_configure("time", foreground=MUTED)
        log_scroll.pack(side="right", fill="y")
        self.chat_log.pack(side="left", fill="both", expand=True)

        self._feedback = tk.Label(
            self, textvariable=self.message, bg=BACKGROUND, fg=MUTED,
            font=(self._family, 10), anchor="w",
        )
        self._feedback.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_controls()

    def _sync_controls(self) -> None:
        self.refresh_button.configure(state="disabled" if self._busy else "normal")
        can_send = not self._busy and self._selected_peer_id is not None and self._selected_peer_id != self._identity_id
        self.chat_entry.configure(state="normal" if can_send else "disabled")
        self.send_button.configure(state="normal" if can_send else "disabled")

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_message("Đang tải danh sách trực tuyến…")
        controller = self._controller

        def on_loaded(users: tuple[OnlineUser, ...]) -> None:
            self.apply_online_users(users)
            self._set_message("")

        self._submit(controller.list_online, on_loaded, on_error=self._failure)

    def apply_online_users(self, users: tuple[OnlineUser, ...]) -> None:
        self._users = {u.session_id: u for u in users}
        self.count_var.set(f"{len(users)} người đang trực tuyến")
        selected = self._selected_peer_id
        self.user_table.delete(*self.user_table.get_children())
        for user in users:
            is_self = user.session_id == self._identity_id
            label = f"{user.name} (Bạn)" if is_self else user.name
            tags = ("self",) if is_self else ()
            self.user_table.insert(
                "", "end", iid=user.session_id,
                values=(label, _ROLE_LABELS[user.role], _ACTIVITY_LABELS[user.activity]),
                tags=tags,
            )
        if selected is not None and selected in self._users:
            self.user_table.selection_set(selected)
        elif selected is not None and selected != self._identity_id:
            self.peer_header_var.set(f"{selected[:8]}… · Đã ngoại tuyến")
        self._sync_controls()

    def _on_peer_selected(self, _event: tk.Event) -> None:
        selection = self.user_table.selection()
        if not selection:
            return
        peer_id = selection[0]
        if peer_id == self._identity_id:
            self._selected_peer_id = None
            self.peer_header_var.set("Chọn người chơi khác để chat riêng")
            self._render_thread(None)
        else:
            self._selected_peer_id = peer_id
            user = self._users.get(peer_id)
            name = user.name if user is not None else peer_id
            self.peer_header_var.set(f"Chat riêng với {name}")
            self._render_thread(peer_id)
            self._set_message("")
        self._sync_controls()

    def _send_private(self) -> None:
        if self._busy or self._selected_peer_id is None or self._selected_peer_id == self._identity_id:
            return
        peer_id = self._selected_peer_id
        text = self.draft_var.get().strip()
        if not text:
            self._set_message("Nhập nội dung tin nhắn trước khi gửi.", ERROR)
            return
        self._set_message("Đang gửi tin nhắn…")
        controller = self._controller

        def on_sent(msg: PrivateChatMessage) -> None:
            self.draft_var.set("")
            self._threads.setdefault(peer_id, []).append(
                ("Bạn", msg.content, _short_time(msg.sent_at), True)
            )
            if self._selected_peer_id == peer_id:
                self._render_thread(peer_id)
            self._set_message("Đã gửi.", SUCCESS)

        self._submit(lambda: controller.send_private_chat(peer_id, text), on_sent, on_error=self._failure)

    def receive_private_message(self, msg: PrivateChatMessage) -> None:
        peer_id = msg.sender_id
        self._threads.setdefault(peer_id, []).append(
            (msg.sender_name, msg.content, _short_time(msg.sent_at), False)
        )
        if self._selected_peer_id is None:
            self._selected_peer_id = peer_id
            self.peer_header_var.set(f"Chat riêng với {msg.sender_name}")
            if peer_id in self._users:
                self.user_table.selection_set(peer_id)
        if self._selected_peer_id == peer_id:
            self._render_thread(peer_id)
        self._sync_controls()

    def _render_thread(self, peer_id: str | None) -> None:
        self.chat_log.configure(state="normal")
        self.chat_log.delete("1.0", "end")
        if peer_id is not None:
            for sender_name, content, time_s, is_self in self._threads.get(peer_id, ()):
                self.chat_log.insert("end", f"[{time_s}] ", ("time",))
                self.chat_log.insert("end", f"{sender_name}: ", ("self" if is_self else "peer",))
                self.chat_log.insert("end", f"{content}\n")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _set_message(self, message: str, color: str = MUTED) -> None:
        self.message.set(message)
        self._feedback.configure(fg=color)

    def _failure(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._on_leave(str(error), True)
        elif isinstance(error, ChatError) and error.code == ErrorCode.UNAUTHENTICATED:
            self._on_login_screen(str(error))
        elif isinstance(error, ChatError):
            self._set_message(str(error), ERROR)
        else:
            LOGGER.error("Online chat failed: %s", type(error).__name__)
            self._set_message("Không hoàn tất được thao tác chat.", ERROR)
