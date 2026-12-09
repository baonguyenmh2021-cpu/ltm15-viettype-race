"""Tkinter Race Result view (UI-08) showing official server ranks and REPLAY."""

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.ui.theme import (
    configure_zebra_tags, get_palette, release_widget_refs, theme_hook, theme_tree_tag,
    theme_widget,
)
from common.enums import ParticipantState, Role
from common.models import RaceResultSnapshot


class ResultView(tk.Frame):
    """Display official race results, save status, and Host REPLAY button."""

    def __init__(
        self,
        parent: tk.Tk,
        *,
        room_id: str,
        room_name: str,
        result: RaceResultSnapshot,
        identity_id: str,
        role: Role,
        is_host: bool,
        font_family: str,
        on_replay: Callable[[], None],
        on_leave: Callable[[], None],
        mistakes_text: str = "",
    ) -> None:
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self.room_id = room_id
        self.race_id = result.race_id
        self._identity_id = identity_id
        self._role = role
        self._is_host = is_host
        self._family = font_family
        self._on_replay = on_replay
        self._on_leave = on_leave
        self._mistakes_text = mistakes_text
        self._busy = False
        self._save_kind = "MUTED"

        self.save_status_var = tk.StringVar(
            self,
            value=(
                "Đang lưu kết quả…" if role is Role.PLAYER
                else "Chế độ Guest: kết quả không lưu vào bảng xếp hạng."
            ),
        )
        self.host_hint_var = tk.StringVar(self)
        self.message = tk.StringVar(self)

        self._build(room_name, result)
        self._update_host_state(is_host)
        theme_hook(self, "refresh_theme")

    def _build(self, room_name: str, result: RaceResultSnapshot) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        heading = tk.Frame(header)
        theme_widget(heading, bg="BACKGROUND")
        heading.pack(side="left", fill="x", expand=True)
        title_lbl = tk.Label(
            heading, text=f"Kết quả · {room_name}",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(title_lbl, bg="BACKGROUND", fg="TEXT")
        title_lbl.pack(fill="x")
        self._save_label = tk.Label(
            heading, textvariable=self.save_status_var,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._save_label, bg="BACKGROUND", fg="MUTED")
        self._save_label.pack(fill="x", pady=(2, 0))

        card = tk.Frame(self, highlightthickness=1)
        theme_widget(card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        card.grid(row=1, column=0, sticky="nsew")
        body = tk.Frame(card)
        theme_widget(body, bg="SURFACE")
        body.pack(fill="both", expand=True, padx=20, pady=18)

        columns = (
            ("rank", "Hạng", 70, False),
            ("name", "Người chơi", 180, True),
            ("status", "Trạng thái", 110, False),
            ("wpm", "WPM", 90, False),
            ("accuracy", "Chính xác", 100, False),
            ("duration", "Thời gian", 100, False),
        )
        table = tk.Frame(body)
        theme_widget(table, bg="SURFACE")
        table.pack(fill="both", expand=True)
        self.table = ttk.Treeview(
            table,
            columns=[col[0] for col in columns],
            show="headings",
            style="Servers.Treeview",
            selectmode="none",
        )
        for key, label, width, stretch in columns:
            self.table.heading(key, text=label, anchor="w")
            self.table.column(key, width=width, minwidth=width, stretch=stretch)
        configure_zebra_tags(self.table)
        theme_tree_tag(self.table, "completed", foreground="SUCCESS")
        theme_tree_tag(self.table, "dnf", foreground="ERROR")
        theme_tree_tag(self.table, "rank1", background="GOLD_BG")
        theme_tree_tag(self.table, "rank2", background="SILVER_BG")
        theme_tree_tag(self.table, "rank3", background="BRONZE_BG")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

        if self._mistakes_text:
            mistakes_lbl = tk.Label(
                body,
                text=f"Phím / ký tự hay gõ sai lượt này: {self._mistakes_text}",
                font=(self._family, 10, "bold"),
                anchor="w",
            )
            theme_widget(mistakes_lbl, bg="SURFACE", fg="BLUE")
            mistakes_lbl.pack(fill="x", pady=(10, 0))

        for idx, item in enumerate(result.results):
            is_self = item.id == self._identity_id
            name = f"{item.name} (Bạn)" if is_self else item.name
            row_tag = "even" if idx % 2 else "odd"
            if item.status is ParticipantState.COMPLETED:
                rank_str = f"#{item.rank}" if item.rank is not None else "—"
                status_str = "Hoàn thành"
                wpm_str = f"{item.wpm:.2f}" if item.wpm is not None else "—"
                acc_str = f"{item.accuracy:.2f}%" if item.accuracy is not None else "—"
                dur_str = (
                    f"{item.duration_ms / 1000:.2f}s"
                    if item.duration_ms is not None else "—"
                )
                tags: tuple[str, ...] = (row_tag, "completed")
                if item.rank in (1, 2, 3):
                    tags = (f"rank{item.rank}", "completed")
            else:
                rank_str = "—"
                status_str = "DNF"
                wpm_str = "—"
                acc_str = "—"
                dur_str = "—"
                tags = (row_tag, "dnf")
            self.table.insert(
                "", "end",
                values=(rank_str, name, status_str, wpm_str, acc_str, dur_str),
                tags=tags,
            )

        footer = tk.Frame(body)
        theme_widget(footer, bg="SURFACE")
        footer.pack(fill="x", pady=(16, 0))
        self.replay_button = ttk.Button(
            footer, text="Chơi lại", command=self._on_replay, style="Connect.TButton",
        )
        self.replay_button.pack(side="left", padx=(0, 8))
        self.leave_button = ttk.Button(
            footer, text="Rời phòng", command=self._on_leave, style="Secondary.TButton",
        )
        self.leave_button.pack(side="left", padx=(0, 12))
        hint_lbl = tk.Label(
            footer, textvariable=self.host_hint_var,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(hint_lbl, bg="SURFACE", fg="MUTED")
        hint_lbl.pack(side="left")

        msg_lbl = tk.Label(
            self, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(msg_lbl, bg="BACKGROUND", fg="ERROR")
        msg_lbl.grid(row=2, column=0, sticky="ew", pady=(10, 0))

    def refresh_theme(self) -> None:
        p = get_palette()
        self._save_label.configure(fg=getattr(p, self._save_kind, p.MUTED))

    def set_host(self, is_host: bool) -> None:
        self._update_host_state(is_host)
        self.set_busy(self._busy)

    def _update_host_state(self, is_host: bool) -> None:
        self._is_host = is_host
        self.host_hint_var.set(
            "Bạn là chủ phòng. Bấm Chơi lại để mở vòng đua mới."
            if is_host else "Đang chờ chủ phòng mở lại phòng chờ."
        )

    def set_save_status(self, status: str) -> None:
        if status == "SAVED":
            self.save_status_var.set("Đã lưu kết quả vào hệ thống.")
            self._save_kind = "SUCCESS"
        elif status == "FAILED":
            self.save_status_var.set("Lưu kết quả thất bại.")
            self._save_kind = "ERROR"
        self.refresh_theme()

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.leave_button.configure(state="disabled" if busy else "normal")
        self.replay_button.configure(
            state="normal" if (not busy and self._is_host) else "disabled"
        )
