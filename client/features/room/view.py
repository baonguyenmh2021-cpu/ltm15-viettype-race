"""Create a room and display its waiting room (UI-05 and UI-06)."""

from datetime import datetime, timedelta, timezone
import math
import time
import tkinter as tk
from collections.abc import Callable
from dataclasses import replace
from tkinter import simpledialog, ttk

from common.constants import MAX_ROOM_PLAYERS, MIN_ROOM_PLAYERS
from common.enums import Difficulty, RoomState, RoomType
from common.models import RoomMember, RoomSnapshot
from common.validators import PASSWORD, ROOM_NAME
from client.ui.theme import (
    ERROR, configure_zebra_tags, get_palette, release_widget_refs, theme_text_tag, theme_tree_tag,
    theme_widget,
)


_DIFFICULTIES = {Difficulty.EASY: "Dễ", Difficulty.MEDIUM: "Vừa", Difficulty.HARD: "Khó"}
_DIFFICULTY_BY_LABEL = {label: level for level, label in _DIFFICULTIES.items()}
_STATES = {
    RoomState.WAITING: "Đang chờ",
    RoomState.COUNTDOWN: "Đếm ngược",
    RoomState.RACING: "Đang đua",
    RoomState.FINISHED: "Đã kết thúc",
}


class CreateRoomDialog(simpledialog.Dialog):
    def body(self, master: tk.Frame) -> ttk.Entry:
        p = get_palette()
        self.configure(bg=p.SURFACE)
        master.configure(bg=p.SURFACE)
        self._room_name = tk.StringVar(self)
        self._capacity = tk.StringVar(self, value="4")
        self._type = tk.StringVar(self, value="Công khai")
        self._difficulty = tk.StringVar(self, value="Dễ")
        self._password = tk.StringVar(self)
        self._error = tk.StringVar(self)
        name_entry = ttk.Entry(master, textvariable=self._room_name, width=31, style="Endpoint.TEntry")
        room_type = ttk.Combobox(master, textvariable=self._type, state="readonly",
                                 values=("Công khai", "Riêng tư"))
        self._password_entry = ttk.Entry(master, textvariable=self._password, show="●",
                                         state="disabled", style="Endpoint.TEntry")
        room_type.bind("<<ComboboxSelected>>", self._update_password)
        rows = (
            ("Tên phòng", name_entry),
            ("Sức chứa", ttk.Combobox(master, state="readonly", textvariable=self._capacity,
                                     values=tuple(range(MIN_ROOM_PLAYERS, MAX_ROOM_PLAYERS + 1)))),
            ("Loại phòng", room_type),
            ("Độ khó", ttk.Combobox(master, state="readonly", textvariable=self._difficulty,
                                   values=("Dễ", "Vừa", "Khó"))),
            ("Mật khẩu phòng", self._password_entry),
        )
        for row, (label, widget) in enumerate(rows):
            ttk.Label(master, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=4)
            widget.grid(row=row, column=1, sticky="ew", padx=8, pady=4)
        ttk.Label(master, textvariable=self._error, foreground=p.ERROR, wraplength=310).grid(
            row=len(rows), column=0, columnspan=2, sticky="w", padx=8, pady=4,
        )
        return name_entry

    def _update_password(self, _event: tk.Event) -> None:
        private = self._type.get() == "Riêng tư"
        self._password_entry.configure(state="normal" if private else "disabled")
        if not private:
            self._password.set("")

    def buttonbox(self) -> None:
        row = ttk.Frame(self)
        ttk.Button(row, text="Tạo phòng", command=self.ok, style="Connect.TButton").pack(side="left", padx=4)
        ttk.Button(row, text="Hủy", command=self.cancel, style="Secondary.TButton").pack(side="left", padx=4)
        row.pack(pady=(0, 12))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self) -> bool:
        if not ROOM_NAME.check(self._room_name.get().strip()):
            self._error.set("Nhập tên phòng từ 1 đến 50 ký tự.")
            return False
        if self._type.get() == "Riêng tư" and not PASSWORD.check(self._password.get()):
            self._error.set("Nhập mật khẩu phòng từ 1 đến 128 ký tự.")
            return False
        return True

    def apply(self) -> None:
        private = self._type.get() == "Riêng tư"
        self.result = {
            "name": self._room_name.get().strip(), "capacity": int(self._capacity.get()),
            "room_type": RoomType.PRIVATE if private else RoomType.PUBLIC,
            "difficulty": {"Dễ": Difficulty.EASY, "Vừa": Difficulty.MEDIUM, "Khó": Difficulty.HARD}[
                self._difficulty.get()
            ],
            "password": self._password.get() if private else None,
        }
        self._password.set("")


class RoomView(tk.Frame):
    """Tkinter waiting room (UI-06) showing members, READY states, and host difficulty."""

    def __init__(
        self,
        parent: tk.Tk,
        snapshot: RoomSnapshot,
        *,
        identity_id: str,
        font_family: str,
        on_leave: Callable[[], None],
        on_ready: Callable[[bool], None] | None = None,
        on_difficulty: Callable[[Difficulty], None] | None = None,
        on_chat: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self.room_id = snapshot.room_id
        self._identity_id = identity_id
        self._family = font_family
        self._on_leave = on_leave
        self._on_ready = on_ready
        self._on_difficulty = on_difficulty
        self._on_chat = on_chat
        self._snapshot = snapshot
        self._busy = False
        self._wait_after_id: str | None = None
        self._wait_deadline_monotonic: float | None = None

        self.title = tk.StringVar(self)
        self.occupancy = tk.StringVar(self)
        self.message = tk.StringVar(self)
        self.difficulty_var = tk.StringVar(self)
        self.difficulty_hint = tk.StringVar(self)
        self.wait_status = tk.StringVar(self)
        self.wait_hint = tk.StringVar(self)
        self.ready_summary = tk.StringVar(self)
        self.chat_draft = tk.StringVar(self)

        self._build()
        self.display(snapshot)

    def _build(self) -> None:
        self.columnconfigure(0, weight=3, uniform="room_cols")
        self.columnconfigure(1, weight=2, uniform="room_cols")
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        heading = tk.Frame(header)
        theme_widget(heading, bg="BACKGROUND")
        heading.pack(side="left", fill="x", expand=True)
        title_lbl = tk.Label(
            heading, textvariable=self.title,
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(title_lbl, bg="BACKGROUND", fg="TEXT")
        title_lbl.pack(fill="x")
        occ_lbl = tk.Label(
            heading, textvariable=self.occupancy,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(occ_lbl, bg="BACKGROUND", fg="MUTED")
        occ_lbl.pack(fill="x", pady=(2, 0))
        self.leave_button = ttk.Button(
            header, text="Rời phòng", command=self._on_leave, style="Secondary.TButton",
        )
        self.leave_button.pack(side="right", anchor="n", pady=(4, 0))

        left_card = tk.Frame(self, highlightthickness=1)
        theme_widget(left_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        left_card.grid(row=1, column=0, sticky="nsew", padx=(0, 16))
        left_body = tk.Frame(left_card)
        theme_widget(left_body, bg="SURFACE")
        left_body.pack(fill="both", expand=True, padx=20, pady=18)

        players_title = tk.Label(
            left_body, text="Danh sách người chơi",
            font=(self._family, 13, "bold"), anchor="w",
        )
        theme_widget(players_title, bg="SURFACE", fg="TEXT")
        players_title.pack(fill="x", pady=(0, 10))

        table = tk.Frame(left_body)
        theme_widget(table, bg="SURFACE")
        table.pack(fill="both", expand=True)
        columns = (
            ("name", "Người chơi", 120, 80, True),
            ("role", "Vai trò", 85, 70, False),
            ("ready", "Trạng thái", 100, 80, False),
        )
        self.members = ttk.Treeview(
            table,
            columns=[col[0] for col in columns],
            show="headings",
            style="Servers.Treeview",
            selectmode="none",
        )
        for key, label, width, minwidth, stretch in columns:
            self.members.heading(key, text=label, anchor="w")
            self.members.column(key, width=width, minwidth=minwidth, stretch=stretch)
        configure_zebra_tags(self.members)
        theme_tree_tag(self.members, "ready", foreground="SUCCESS")
        theme_tree_tag(self.members, "not_ready", foreground="MUTED")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.members.yview)
        self.members.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.members.pack(side="left", fill="both", expand=True)

        diff_card = tk.Frame(left_body, highlightthickness=1)
        theme_widget(diff_card, bg="SURFACE_ALT", highlightbackground="BORDER", highlightcolor="BORDER")
        diff_card.pack(fill="x", pady=(14, 0))
        diff_inner = tk.Frame(diff_card)
        theme_widget(diff_inner, bg="SURFACE_ALT")
        diff_inner.pack(fill="x", padx=12, pady=10)
        diff_header = tk.Frame(diff_inner)
        theme_widget(diff_header, bg="SURFACE_ALT")
        diff_header.pack(fill="x")
        diff_lbl = tk.Label(
            diff_header, text="Độ khó (Chủ phòng)",
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(diff_lbl, bg="SURFACE_ALT", fg="TEXT")
        diff_lbl.pack(side="left")
        self.difficulty_picker = ttk.Combobox(
            diff_inner,
            textvariable=self.difficulty_var,
            values=tuple(_DIFFICULTIES.values()),
            state="readonly",
        )
        self.difficulty_picker.pack(fill="x", pady=(6, 4))
        self.difficulty_picker.bind("<<ComboboxSelected>>", self._on_difficulty_selected)
        diff_hint_lbl = tk.Label(
            diff_inner, textvariable=self.difficulty_hint,
            font=(self._family, 9), anchor="w",
        )
        theme_widget(diff_hint_lbl, bg="SURFACE_ALT", fg="MUTED")
        diff_hint_lbl.pack(fill="x")

        right_card = tk.Frame(self, highlightthickness=1)
        theme_widget(right_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        right_card.grid(row=1, column=1, sticky="nsew")
        right_body = tk.Frame(right_card)
        theme_widget(right_body, bg="SURFACE")
        right_body.pack(fill="both", expand=True, padx=20, pady=18)

        status_box = tk.Frame(right_body, highlightthickness=1)
        theme_widget(status_box, bg="BLUE_SOFT", highlightbackground="BLUE_LIGHT", highlightcolor="BLUE_LIGHT")
        status_box.pack(fill="x", pady=(0, 12))
        status_inner = tk.Frame(status_box)
        theme_widget(status_inner, bg="BLUE_SOFT")
        status_inner.pack(fill="x", padx=14, pady=12)
        wait_cap = tk.Label(
            status_inner, text="TRẠNG THÁI CHỜ",
            font=(self._family, 8, "bold"), anchor="center",
        )
        theme_widget(wait_cap, bg="BLUE_SOFT", fg="MUTED")
        wait_cap.pack(fill="x")
        wait_val = tk.Label(
            status_inner, textvariable=self.wait_status,
            font=(self._family, 22, "bold"), anchor="center",
        )
        theme_widget(wait_val, bg="BLUE_SOFT", fg="BLUE")
        wait_val.pack(fill="x", pady=(4, 2))
        wait_hint_label = tk.Label(
            status_inner, textvariable=self.wait_hint,
            font=(self._family, 9), anchor="center", justify="center", wraplength=200,
        )
        theme_widget(wait_hint_label, bg="BLUE_SOFT", fg="MUTED")
        wait_hint_label.pack(fill="x")
        wait_hint_label.bind("<Configure>", lambda event: wait_hint_label.configure(wraplength=max(120, event.width)))

        ready_sum_lbl = tk.Label(
            right_body, textvariable=self.ready_summary,
            font=(self._family, 11, "bold"), anchor="w",
        )
        theme_widget(ready_sum_lbl, bg="SURFACE", fg="TEXT")
        ready_sum_lbl.pack(fill="x", pady=(0, 8))

        self.ready_button = ttk.Button(
            right_body, text="Sẵn sàng", command=self._toggle_ready, style="Success.TButton",
        )
        self.ready_button.pack(fill="x", pady=(0, 10))

        sep1 = tk.Frame(right_body, height=1)
        theme_widget(sep1, bg="BORDER")
        sep1.pack(fill="x", pady=(4, 12))
        rule_hint = tk.Label(
            right_body,
            text=f"Phòng tự động đếm ngược khi tất cả sẵn sàng hoặc hết 30s (tối thiểu {MIN_ROOM_PLAYERS} người).",
            font=(self._family, 9), anchor="w", justify="left", wraplength=180,
        )
        theme_widget(rule_hint, bg="SURFACE", fg="MUTED")
        rule_hint.pack(fill="x")
        rule_hint.bind("<Configure>", lambda event: rule_hint.configure(wraplength=max(120, event.width)))

        sep2 = tk.Frame(right_body, height=1)
        theme_widget(sep2, bg="BORDER")
        sep2.pack(fill="x", pady=(10, 8))
        chat_title = tk.Label(
            right_body, text="Chat phòng",
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(chat_title, bg="SURFACE", fg="TEXT")
        chat_title.pack(fill="x", pady=(0, 4))

        chat_input_row = tk.Frame(right_body)
        theme_widget(chat_input_row, bg="SURFACE")
        chat_input_row.pack(side="bottom", fill="x", pady=(6, 0))
        self.chat_entry = ttk.Entry(chat_input_row, textvariable=self.chat_draft, style="Endpoint.TEntry")
        self.chat_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.chat_entry.bind("<Return>", lambda _event: self._submit_chat())
        self.chat_send_button = ttk.Button(
            chat_input_row, text="Gửi", style="Secondary.TButton", command=self._submit_chat,
        )
        self.chat_send_button.pack(side="right")

        chat_box = tk.Frame(right_body, highlightthickness=1)
        theme_widget(chat_box, bg="SURFACE_ALT", highlightbackground="BORDER", highlightcolor="BORDER")
        chat_box.pack(fill="both", expand=True)
        self.chat_log = tk.Text(
            chat_box,
            height=4,
            wrap="word",
            font=(self._family, 9),
            relief="flat",
            padx=8,
            pady=6,
            state="disabled",
        )
        theme_widget(self.chat_log, bg="SURFACE_ALT", fg="TEXT", insertbackground="TEXT")
        chat_scroll = ttk.Scrollbar(chat_box, orient="vertical", command=self.chat_log.yview)
        self.chat_log.configure(yscrollcommand=chat_scroll.set)
        theme_text_tag(self.chat_log, "self", foreground="BLUE")
        theme_text_tag(self.chat_log, "peer", foreground="TEXT")
        theme_text_tag(self.chat_log, "time", foreground="MUTED")
        chat_scroll.pack(side="right", fill="y")
        self.chat_log.pack(side="left", fill="both", expand=True)

        msg_lbl = tk.Label(
            self, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(msg_lbl, bg="BACKGROUND", fg="ERROR")
        msg_lbl.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))

    @property
    def snapshot(self) -> RoomSnapshot:
        """Return the latest displayed room snapshot."""
        return self._snapshot

    def _current_member(self) -> RoomMember | None:
        return next((m for m in self._snapshot.members if m.id == self._identity_id), None)

    def display(self, snapshot: RoomSnapshot) -> None:
        """Render the authoritative room snapshot onto the waiting room widgets."""
        self._snapshot = snapshot
        self.room_id = snapshot.room_id
        self.title.set(snapshot.room_name)
        self.occupancy.set(
            f"{len(snapshot.members)}/{snapshot.capacity} người"
            f" · {_DIFFICULTIES[snapshot.difficulty]} · {_STATES[snapshot.state]}"
        )
        self.difficulty_var.set(_DIFFICULTIES[snapshot.difficulty])

        is_host = snapshot.host_id == self._identity_id
        self.difficulty_hint.set(
            "Đổi độ khó sẽ đặt lại trạng thái sẵn sàng của cả phòng."
            if is_host else "Chỉ chủ phòng có thể thay đổi độ khó."
        )

        self.members.delete(*self.members.get_children())
        ready_count = 0
        for idx, member in enumerate(snapshot.members):
            if member.ready:
                ready_count += 1
            name = f"{member.name} (Bạn)" if member.id == self._identity_id else member.name
            role = "★ Chủ phòng" if member.id == snapshot.host_id else "Thành viên"
            # Preserve exact "Chủ phòng" / "Thành viên" strings expected by tests
            role = "Chủ phòng" if member.id == snapshot.host_id else "Thành viên"
            ready_label = "Sẵn sàng" if member.ready else "Chưa sẵn sàng"
            row_tag = "even" if idx % 2 else "odd"
            tag = "ready" if member.ready else "not_ready"
            self.members.insert("", "end", values=(name, role, ready_label), tags=(row_tag, tag))

        self.ready_summary.set(f"{ready_count}/{len(snapshot.members)} đã sẵn sàng")

        if snapshot.state is RoomState.WAITING:
            if snapshot.wait_remaining_ms is not None:
                self._wait_deadline_monotonic = time.monotonic() + (snapshot.wait_remaining_ms / 1000.0)
                seconds = max(0, math.ceil(snapshot.wait_remaining_ms / 1000))
                self.wait_status.set(f"{seconds}s")
                self.wait_hint.set("Tự động bắt đầu khi hết giờ hoặc tất cả sẵn sàng.")
                self._schedule_wait_tick()
            elif len(snapshot.members) < MIN_ROOM_PLAYERS:
                self._cancel_wait_tick()
                self.wait_status.set("Chờ người chơi")
                self.wait_hint.set(f"Cần tối thiểu {MIN_ROOM_PLAYERS} người để bắt đầu.")
            else:
                self._cancel_wait_tick()
                self.wait_status.set("Đang chờ")
                self.wait_hint.set("Nhấn Sẵn sàng để chuẩn bị xuất phát.")
        else:
            self._cancel_wait_tick()
            self.wait_status.set(_STATES[snapshot.state])
            self.wait_hint.set("Phòng không nhận thay đổi sẵn sàng ở trạng thái hiện tại.")

        me = self._current_member()
        is_ready = me is not None and me.ready
        self.ready_button.configure(
            text="Hủy sẵn sàng" if is_ready else "Sẵn sàng",
            style="Secondary.TButton" if is_ready else "Success.TButton",
        )
        self._sync_controls()

    def apply_ready(self, ready: bool) -> None:
        """Apply a confirmed READY/UNREADY state locally until ROOM_UPDATE arrives."""
        members = tuple(
            replace(member, ready=ready) if member.id == self._identity_id else member
            for member in self._snapshot.members
        )
        self.display(replace(self._snapshot, members=members))

    def reset_difficulty_selection(self) -> None:
        """Restore the combobox to the snapshot's confirmed difficulty."""
        self.difficulty_var.set(_DIFFICULTIES[self._snapshot.difficulty])

    def set_busy(self, busy: bool) -> None:
        """Enable or disable interactive controls while a network request is in flight."""
        self._busy = busy
        self._sync_controls()

    def _sync_controls(self) -> None:
        waiting = self._snapshot.state is RoomState.WAITING
        is_host = self._snapshot.host_id == self._identity_id
        me = self._current_member()
        self.leave_button.configure(state="disabled" if self._busy else "normal")
        self.ready_button.configure(
            state="normal" if (not self._busy and waiting and me is not None) else "disabled"
        )
        self.difficulty_picker.configure(
            state="readonly" if (not self._busy and waiting and is_host) else "disabled"
        )
        can_chat = not self._busy and self._on_chat is not None
        self.chat_entry.configure(state="normal" if can_chat else "disabled")
        self.chat_send_button.configure(state="normal" if can_chat else "disabled")

    def append_chat(self, sender_name: str, content: str, sent_at: str, *, is_self: bool) -> None:
        try:
            dt = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
            time_s = dt.astimezone(timezone(timedelta(hours=7))).strftime("%H:%M")
        except ValueError:
            time_s = "--:--"
        self.chat_log.configure(state="normal")
        self.chat_log.insert("end", f"[{time_s}] ", ("time",))
        self.chat_log.insert("end", f"{sender_name}: ", ("self" if is_self else "peer",))
        self.chat_log.insert("end", f"{content}\n")
        self.chat_log.see("end")
        self.chat_log.configure(state="disabled")

    def _submit_chat(self) -> None:
        if self._busy or self._on_chat is None:
            return
        text = self.chat_draft.get().strip()
        if not text:
            return
        self.message.set("")
        self.chat_draft.set("")
        self._on_chat(text)

    def destroy(self) -> None:
        self._cancel_wait_tick()
        super().destroy()
        release_widget_refs(self)

    def _schedule_wait_tick(self) -> None:
        if self._wait_after_id is not None:
            return
        self._wait_after_id = self.after(250, self._tick_wait_timer)

    def _cancel_wait_tick(self) -> None:
        self._wait_deadline_monotonic = None
        if self._wait_after_id is not None:
            self.after_cancel(self._wait_after_id)
            self._wait_after_id = None

    def _tick_wait_timer(self) -> None:
        self._wait_after_id = None
        if self._wait_deadline_monotonic is None or self._snapshot.state is not RoomState.WAITING:
            return
        remaining = max(0, math.ceil(self._wait_deadline_monotonic - time.monotonic()))
        self.wait_status.set(f"{remaining}s")
        if remaining > 0:
            self._schedule_wait_tick()

    def _toggle_ready(self) -> None:
        if self._busy or self._snapshot.state is not RoomState.WAITING:
            return
        me = self._current_member()
        if me is None or self._on_ready is None:
            return
        self.message.set("")
        self._on_ready(not me.ready)

    def _on_difficulty_selected(self, _event: tk.Event) -> None:
        chosen = _DIFFICULTY_BY_LABEL.get(self.difficulty_var.get())
        if (
            self._busy
            or chosen is None
            or chosen is self._snapshot.difficulty
            or self._snapshot.state is not RoomState.WAITING
            or self._snapshot.host_id != self._identity_id
            or self._on_difficulty is None
        ):
            self.reset_difficulty_selection()
            return
        self.message.set("")
        self._on_difficulty(chosen)
