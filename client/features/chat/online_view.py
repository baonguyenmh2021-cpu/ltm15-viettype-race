"""Online Players, Global Chat, and 1-to-1 Private Chat view."""

import logging
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from tkinter import ttk

from client.features.chat.controller import (
    ChatController, ChatError, GlobalChatMessage, OnlineUser, PrivateChatMessage,
)
from client.ui.theme import (
    ERROR, MUTED, SUCCESS, configure_zebra_tags, get_palette, release_widget_refs,
    resolve_theme_color, theme_hook, theme_text_tag, theme_tree_tag, theme_widget,
)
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
    """Show active participants with pinned Global Chat and 1-to-1 private messaging."""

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
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self._controller = controller
        self._identity_id = identity_id
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False

        self._users: dict[str, OnlineUser] = {}
        self._selected_peer_id: str | None = None  # None = Global Chat active
        self._global_messages: list[tuple[str, str, str, bool]] = []
        self._threads: dict[str, list[tuple[str, str, str, bool]]] = {}
        self._global_unread = 0
        self._peer_unread: dict[str, int] = {}
        self._feedback_kind = "MUTED"

        self.peer_header_var = tk.StringVar(self, value="Kênh chat chung (Tất cả)")
        self.channel_hint_var = tk.StringVar(
            self, value="Mọi người chơi đang trực tuyến đều thấy tin nhắn ở đây.",
        )
        self.count_var = tk.StringVar(self, value="0 người đang trực tuyến")
        self.draft_var = tk.StringVar(self)
        self.message = tk.StringVar(self)

        self._build()
        self.refresh_theme()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=5, uniform="online_cols")
        self.columnconfigure(1, weight=6, uniform="online_cols")
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        hdr_lbl = tk.Label(
            header, text="Trực tuyến & Chat",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(hdr_lbl, bg="BACKGROUND", fg="TEXT")
        hdr_lbl.pack(side="left", fill="x", expand=True)
        cnt_lbl = tk.Label(
            header, textvariable=self.count_var,
            font=(self._family, 10),
        )
        theme_widget(cnt_lbl, bg="BACKGROUND", fg="MUTED")
        cnt_lbl.pack(side="left", padx=(0, 12))
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        left_card = tk.Frame(self, highlightthickness=1)
        theme_widget(left_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        left_card.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        left_body = tk.Frame(left_card)
        theme_widget(left_body, bg="SURFACE")
        left_body.pack(fill="both", expand=True, padx=16, pady=14)

        self._global_channel_frame = tk.Frame(left_body, highlightthickness=1)
        self._global_channel_frame.pack(fill="x", pady=(0, 12))
        self.global_channel_button = tk.Button(
            self._global_channel_frame,
            text="🌐  Kênh chat chung (Tất cả)",
            font=(self._family, 10, "bold"),
            anchor="w",
            relief="flat",
            bd=0,
            padx=12,
            pady=9,
            cursor="hand2",
            command=self.select_global_chat,
        )
        self.global_channel_button.pack(fill="x")

        left_title = tk.Label(
            left_body, text="Người chơi đang trực tuyến",
            font=(self._family, 11, "bold"), anchor="w",
        )
        theme_widget(left_title, bg="SURFACE", fg="TEXT")
        left_title.pack(fill="x", pady=(0, 8))

        cols = (
            ("name", "Tên", 150, True),
            ("role", "Loại", 80, False),
            ("activity", "Trạng thái", 95, False),
        )
        table_box = tk.Frame(left_body)
        theme_widget(table_box, bg="SURFACE")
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
        configure_zebra_tags(self.user_table)
        theme_tree_tag(self.user_table, "self", foreground="BLUE", background="BLUE_SOFT")
        theme_tree_tag(self.user_table, "unread", foreground="BLUE")
        scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.user_table.yview)
        self.user_table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.user_table.pack(side="left", fill="both", expand=True)
        self.user_table.bind("<<TreeviewSelect>>", self._on_peer_selected)

        right_card = tk.Frame(self, highlightthickness=1)
        theme_widget(right_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        right_card.grid(row=1, column=1, sticky="nsew")
        right_body = tk.Frame(right_card)
        theme_widget(right_body, bg="SURFACE")
        right_body.pack(fill="both", expand=True, padx=16, pady=14)

        peer_lbl = tk.Label(
            right_body, textvariable=self.peer_header_var,
            font=(self._family, 13, "bold"), anchor="w",
        )
        theme_widget(peer_lbl, bg="SURFACE", fg="TEXT")
        peer_lbl.pack(fill="x")
        hint_lbl = tk.Label(
            right_body, textvariable=self.channel_hint_var,
            font=(self._family, 9), anchor="w",
        )
        theme_widget(hint_lbl, bg="SURFACE", fg="MUTED")
        hint_lbl.pack(fill="x", pady=(2, 8))

        input_row = tk.Frame(right_body)
        theme_widget(input_row, bg="SURFACE")
        input_row.pack(side="bottom", fill="x", pady=(8, 0))
        self.chat_entry = ttk.Entry(input_row, textvariable=self.draft_var, style="Endpoint.TEntry")
        self.chat_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.chat_entry.bind("<Return>", lambda _event: self._send_message())
        self.send_button = ttk.Button(
            input_row, text="Gửi", style="Connect.TButton", command=self._send_message,
        )
        self.send_button.pack(side="right")

        log_box = tk.Frame(right_body, highlightthickness=1)
        theme_widget(log_box, bg="SURFACE_ALT", highlightbackground="BORDER", highlightcolor="BORDER")
        log_box.pack(fill="both", expand=True)
        self.chat_log = tk.Text(
            log_box,
            wrap="word",
            font=(self._family, 10),
            relief="flat",
            padx=10,
            pady=8,
            state="disabled",
        )
        theme_widget(self.chat_log, bg="SURFACE_ALT", fg="TEXT", insertbackground="TEXT")
        log_scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.chat_log.yview)
        self.chat_log.configure(yscrollcommand=log_scroll.set)
        theme_text_tag(self.chat_log, "self", foreground="BLUE")
        theme_text_tag(self.chat_log, "peer", foreground="TEXT")
        theme_text_tag(self.chat_log, "time", foreground="MUTED")
        theme_text_tag(self.chat_log, "empty", foreground="MUTED")
        log_scroll.pack(side="right", fill="y")
        self.chat_log.pack(side="left", fill="both", expand=True)

        self._feedback = tk.Label(
            self, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._feedback, bg="BACKGROUND", fg="MUTED")
        self._feedback.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        theme_hook(self, "refresh_theme")
        self._render_active_thread()

    def refresh_theme(self) -> None:
        self._feedback.configure(fg=resolve_theme_color(self._feedback_kind))
        self._sync_global_channel_style()

    def _sync_global_channel_style(self) -> None:
        p = get_palette()
        is_global = self._selected_peer_id is None
        suffix = f"  ·  {self._global_unread} mới" if self._global_unread > 0 else ""
        self.global_channel_button.configure(text=f"🌐  Kênh chat chung (Tất cả){suffix}")
        if is_global:
            self._global_channel_frame.configure(bg=p.BLUE_SOFT, highlightbackground=p.BLUE, highlightcolor=p.BLUE)
            self.global_channel_button.configure(
                bg=p.BLUE_SOFT, fg=p.BLUE, activebackground=p.BLUE_LIGHT, activeforeground=p.BLUE,
            )
        else:
            border = p.BLUE if self._global_unread > 0 else p.BORDER
            fg = p.BLUE if self._global_unread > 0 else p.TEXT
            self._global_channel_frame.configure(bg=p.SURFACE_ALT, highlightbackground=border, highlightcolor=border)
            self.global_channel_button.configure(
                bg=p.SURFACE_ALT, fg=fg, activebackground=p.BLUE_SOFT, activeforeground=p.BLUE,
            )

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_controls()

    def _sync_controls(self) -> None:
        self.refresh_button.configure(state="disabled" if self._busy else "normal")
        self.global_channel_button.configure(state="disabled" if self._busy else "normal")
        can_send = not self._busy and self._selected_peer_id != self._identity_id
        self.chat_entry.configure(state="normal" if can_send else "disabled")
        self.send_button.configure(state="normal" if can_send else "disabled")

    def _format_user_label(self, user: OnlineUser) -> str:
        if user.session_id == self._identity_id:
            return f"{user.name} (Bạn)"
        unread = self._peer_unread.get(user.session_id, 0)
        return f"{user.name}  ({unread} mới)" if unread > 0 else user.name

    def _refresh_user_row(self, peer_id: str) -> None:
        user = self._users.get(peer_id)
        if user is None or not self.user_table.exists(peer_id):
            return
        unread = self._peer_unread.get(peer_id, 0)
        idx = self.user_table.index(peer_id)
        base_tag = "even" if idx % 2 else "odd"
        tags = ("unread", base_tag) if unread > 0 else (base_tag,)
        self.user_table.item(
            peer_id,
            values=(self._format_user_label(user), _ROLE_LABELS[user.role], _ACTIVITY_LABELS[user.activity]),
            tags=tags,
        )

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
        for idx, user in enumerate(users):
            is_self = user.session_id == self._identity_id
            unread = 0 if is_self else self._peer_unread.get(user.session_id, 0)
            row_tag = "even" if idx % 2 else "odd"
            if is_self:
                tags: tuple[str, ...] = ("self",)
            elif unread > 0:
                tags = ("unread", row_tag)
            else:
                tags = (row_tag,)
            self.user_table.insert(
                "", "end", iid=user.session_id,
                values=(self._format_user_label(user), _ROLE_LABELS[user.role], _ACTIVITY_LABELS[user.activity]),
                tags=tags,
            )
        if selected is not None and selected in self._users:
            self.user_table.selection_set(selected)
        elif selected is not None and selected != self._identity_id:
            self.peer_header_var.set(f"{selected[:8]}… · Đã ngoại tuyến")
        self._sync_global_channel_style()
        self._sync_controls()

    def select_global_chat(self) -> None:
        """Switch the right chat pane to the shared Global Chat channel."""
        self._selected_peer_id = None
        self._global_unread = 0
        current_sel = self.user_table.selection()
        if current_sel:
            self.user_table.selection_remove(current_sel)
        self.peer_header_var.set("Kênh chat chung (Tất cả)")
        self.channel_hint_var.set("Mọi người chơi đang trực tuyến đều thấy tin nhắn ở đây.")
        self._set_message("")
        self._sync_global_channel_style()
        self._render_active_thread()
        self._sync_controls()

    def _on_peer_selected(self, _event: tk.Event) -> None:
        selection = self.user_table.selection()
        if not selection:
            return
        peer_id = selection[0]
        if peer_id == self._identity_id:
            self.select_global_chat()
            return
        self._selected_peer_id = peer_id
        self._peer_unread.pop(peer_id, None)
        self._refresh_user_row(peer_id)
        user = self._users.get(peer_id)
        name = user.name if user is not None else peer_id
        self.peer_header_var.set(f"Chat riêng với {name}")
        self.channel_hint_var.set("Chỉ bạn và người chơi này nhìn thấy cuộc trò chuyện.")
        self._sync_global_channel_style()
        self._render_active_thread()
        self._set_message("")
        self._sync_controls()

    def _send_private(self) -> None:
        self._send_message()

    def _send_message(self) -> None:
        if self._busy or self._selected_peer_id == self._identity_id:
            return
        text = self.draft_var.get().strip()
        if not text:
            self._set_message("Nhập nội dung tin nhắn trước khi gửi.", ERROR)
            return
        controller = self._controller
        if self._selected_peer_id is None:
            self._set_message("Đang gửi vào chat chung…")

            def on_global_sent(msg: GlobalChatMessage) -> None:
                self.draft_var.set("")
                self._global_messages.append(("Bạn", msg.content, _short_time(msg.sent_at), True))
                if self._selected_peer_id is None:
                    self._render_active_thread()
                self._set_message("Đã gửi vào chat chung.", SUCCESS)

            self._submit(lambda: controller.send_global_chat(text), on_global_sent, on_error=self._failure)
            return

        peer_id = self._selected_peer_id
        self._set_message("Đang gửi tin nhắn riêng…")

        def on_private_sent(msg: PrivateChatMessage) -> None:
            self.draft_var.set("")
            self._threads.setdefault(peer_id, []).append(
                ("Bạn", msg.content, _short_time(msg.sent_at), True)
            )
            if self._selected_peer_id == peer_id:
                self._render_active_thread()
            self._set_message("Đã gửi.", SUCCESS)

        self._submit(lambda: controller.send_private_chat(peer_id, text), on_private_sent, on_error=self._failure)

    def receive_global_message(self, msg: GlobalChatMessage) -> None:
        is_self = msg.sender_id == self._identity_id
        sender_label = "Bạn" if is_self else msg.sender_name
        self._global_messages.append((sender_label, msg.content, _short_time(msg.sent_at), is_self))
        if self._selected_peer_id is None:
            self._render_active_thread()
        elif not is_self:
            self._global_unread += 1
            self._sync_global_channel_style()
        self._sync_controls()

    def receive_private_message(self, msg: PrivateChatMessage) -> None:
        peer_id = msg.sender_id
        self._threads.setdefault(peer_id, []).append(
            (msg.sender_name, msg.content, _short_time(msg.sent_at), False)
        )
        if self._selected_peer_id == peer_id:
            self._render_active_thread()
        else:
            self._peer_unread[peer_id] = self._peer_unread.get(peer_id, 0) + 1
            self._refresh_user_row(peer_id)
            if self._selected_peer_id is None:
                self._set_message(f"Tin nhắn riêng mới từ {msg.sender_name} (chọn ở cột trái để xem).")
        self._sync_controls()

    def _render_active_thread(self) -> None:
        self._render_thread(self._selected_peer_id)

    def _render_thread(self, peer_id: str | None) -> None:
        self.chat_log.configure(state="normal")
        self.chat_log.delete("1.0", "end")
        messages = self._global_messages if peer_id is None else self._threads.get(peer_id, [])
        if not messages:
            placeholder = (
                "Chưa có tin nhắn nào trong kênh chat chung. Hãy gửi lời chào đầu tiên!\n"
                if peer_id is None
                else "Chưa có tin nhắn riêng nào trong cuộc trò chuyện này.\n"
            )
            self.chat_log.insert("end", placeholder, ("empty",))
        else:
            for sender_name, content, time_s, is_self in messages:
                self.chat_log.insert("end", f"[{time_s}] ", ("time",))
                self.chat_log.insert("end", f"{sender_name}: ", ("self" if is_self else "peer",))
                self.chat_log.insert("end", f"{content}\n")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _set_message(self, message: str, color: str = MUTED) -> None:
        self.message.set(message)
        self._feedback_kind = color
        self._feedback.configure(fg=resolve_theme_color(color))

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
