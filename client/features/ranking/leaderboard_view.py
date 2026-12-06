"""Weekly Leaderboard view (UI-13) showing Top 3 cards and paginated rankings."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.ranking.controller import (
    LeaderboardPage, RankingController, RankingError, recent_vietnam_weeks,
)
from client.ui.theme import BACKGROUND, BLUE, BORDER, ERROR, MUTED, SURFACE, TEXT
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)


class LeaderboardView(tk.Frame):
    """Display weekly best WPM rankings (Asia/Ho_Chi_Minh Monday-Sunday)."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: RankingController,
        *,
        player_id: int | None,
        font_family: str,
        submit: Callable,
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
    ) -> None:
        super().__init__(parent, bg=BACKGROUND)
        self._controller = controller
        self._player_id = player_id
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False
        self._page: LeaderboardPage | None = None
        self._weeks = recent_vietnam_weeks()
        self._week_by_label = {label: iso for iso, label in self._weeks}
        self._week_iso = self._weeks[0][0]

        self.week_var = tk.StringVar(self, value=self._weeks[0][1])
        self.message = tk.StringVar(self)
        self.page_label = tk.StringVar(self)
        self._podium_vars: list[tuple[tk.StringVar, tk.StringVar, tk.StringVar]] = []

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        header = tk.Frame(self, bg=BACKGROUND)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        tk.Label(
            header, text="Bảng xếp hạng tuần", bg=BACKGROUND, fg=TEXT,
            font=(self._family, 22, "bold"), anchor="w",
        ).pack(side="left", fill="x", expand=True)
        self.week_picker = ttk.Combobox(
            header,
            textvariable=self.week_var,
            values=[label for _, label in self._weeks],
            state="readonly",
            width=28,
        )
        self.week_picker.pack(side="right", padx=(8, 0))
        self.week_picker.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        podium = tk.Frame(self, bg=BACKGROUND)
        podium.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        for col in range(3):
            podium.columnconfigure(col, weight=1, uniform="podium")
        # Visual order: Hạng 2 | Hạng 1 | Hạng 3 (matches UI-13 mockup)
        for col, rank_num in enumerate((2, 1, 3)):
            card = tk.Frame(
                podium, bg=SURFACE,
                highlightbackground=BLUE if rank_num == 1 else BORDER,
                highlightthickness=1,
            )
            padx = (0, 10) if col < 2 else (0, 0)
            card.grid(row=0, column=col, sticky="nsew", padx=padx)
            inner = tk.Frame(card, bg=SURFACE)
            inner.pack(fill="both", expand=True, padx=16, pady=14)
            tk.Label(
                inner, text=f"Hạng {rank_num}", bg=SURFACE,
                fg=BLUE if rank_num == 1 else MUTED,
                font=(self._family, 9, "bold"),
            ).pack()
            name_var = tk.StringVar(self, value="—")
            wpm_var = tk.StringVar(self, value="—")
            acc_var = tk.StringVar(self, value="")
            tk.Label(
                inner, textvariable=name_var, bg=SURFACE, fg=TEXT,
                font=(self._family, 13, "bold"),
            ).pack(pady=(4, 2))
            tk.Label(
                inner, textvariable=wpm_var, bg=SURFACE, fg=TEXT,
                font=(self._family, 18, "bold"),
            ).pack()
            tk.Label(
                inner, textvariable=acc_var, bg=SURFACE, fg=MUTED,
                font=(self._family, 10),
            ).pack(pady=(2, 0))
            self._podium_vars.append((name_var, wpm_var, acc_var))

        card = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        card.grid(row=2, column=0, sticky="nsew")
        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=18, pady=16)

        columns = (
            ("rank", "Hạng", 70, False),
            ("name", "Người chơi", 200, True),
            ("wpm", "WPM", 100, False),
            ("accuracy", "Accuracy", 100, False),
        )
        table_box = tk.Frame(body, bg=SURFACE)
        table_box.pack(fill="both", expand=True)
        self.table = ttk.Treeview(
            table_box,
            columns=[c[0] for c in columns],
            show="headings",
            style="Servers.Treeview",
            selectmode="none",
        )
        for key, label, width, stretch in columns:
            self.table.heading(key, text=label, anchor="w")
            self.table.column(key, width=width, minwidth=width, stretch=stretch)
        self.table.tag_configure("self", foreground=BLUE)
        scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

        footer = tk.Frame(body, bg=SURFACE)
        footer.pack(fill="x", pady=(10, 0))
        self._feedback = tk.Label(
            footer, textvariable=self.message, bg=SURFACE, fg=MUTED,
            font=(self._family, 10), anchor="w",
        )
        self._feedback.pack(side="left")
        self.next_button = ttk.Button(
            footer, text="Trang sau", style="Secondary.TButton", command=lambda: self._move(1),
        )
        self.next_button.pack(side="right")
        self.previous_button = ttk.Button(
            footer, text="Trang trước", style="Secondary.TButton", command=lambda: self._move(-1),
        )
        self.previous_button.pack(side="right", padx=(8, 6))
        tk.Label(
            footer, textvariable=self.page_label, bg=SURFACE, fg=MUTED,
            font=(self._family, 10),
        ).pack(side="right")

        tk.Label(
            self,
            text="Chỉ xét Multiplayer COMPLETED, Accuracy ≥ 80%. Tuần tính theo giờ Việt Nam (Thứ Hai – Chủ Nhật).",
            bg=BACKGROUND, fg=MUTED, font=(self._family, 9), anchor="w",
        ).grid(row=3, column=0, sticky="ew", pady=(8, 0))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.configure(state="disabled" if busy else "normal")
        self.week_picker.configure(state="disabled" if busy else "readonly")
        page = self._page
        can_back = not busy and page is not None and page.page > 1
        can_fwd = not busy and page is not None and page.page * page.page_size < page.total
        self.previous_button.configure(state="normal" if can_back else "disabled")
        self.next_button.configure(state="normal" if can_fwd else "disabled")

    def refresh(self) -> None:
        week_iso = self._week_by_label.get(self.week_var.get(), self._weeks[0][0])
        self._load(week_iso, 1)

    def _move(self, offset: int) -> None:
        if self._page is not None:
            self._load(self._week_iso, self._page.page + offset)

    def _load(self, week_start: str, page: int) -> None:
        if self._busy:
            return
        self._week_iso = week_start
        self._set_message("Đang tải bảng xếp hạng…")
        controller = self._controller

        def display(result: LeaderboardPage) -> None:
            self._page = result
            self.table.delete(*self.table.get_children())
            for entry in result.entries:
                is_self = self._player_id is not None and entry.player_id == self._player_id
                name = f"{entry.display_name} (Bạn)" if is_self else entry.display_name
                tags = ("self",) if is_self else ()
                self.table.insert(
                    "", "end",
                    values=(entry.rank, name, f"{entry.wpm:.2f}", f"{entry.accuracy:.1f}%"),
                    tags=tags,
                )
            if result.page == 1:
                by_rank = {entry.rank: entry for entry in result.entries[:3]}
                for idx, rank_num in enumerate((2, 1, 3)):
                    name_var, wpm_var, acc_var = self._podium_vars[idx]
                    item = by_rank.get(rank_num)
                    if item is None:
                        name_var.set("—")
                        wpm_var.set("—")
                        acc_var.set("")
                    else:
                        name_var.set(item.display_name)
                        wpm_var.set(f"{item.wpm:.2f} WPM")
                        acc_var.set(f"{item.accuracy:.1f}% Accuracy")
            self.page_label.set(f"Trang {result.page} · {result.total} người chơi")
            self._set_message("" if result.entries else "Chưa có thành tích đủ điều kiện trong tuần này.")

        self._submit(
            lambda: controller.get_leaderboard(week_start=week_start, page=page),
            display,
            on_error=self._failure,
        )

    def _set_message(self, message: str, color: str = MUTED) -> None:
        self.message.set(message)
        self._feedback.configure(fg=color)

    def _failure(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._on_leave(str(error), True)
        elif isinstance(error, RankingError) and error.code == ErrorCode.UNAUTHENTICATED:
            self._on_login_screen(str(error))
        elif isinstance(error, RankingError):
            self._set_message(str(error), ERROR)
        else:
            LOGGER.error("Leaderboard query failed: %s", type(error).__name__)
            self._set_message("Không tải được bảng xếp hạng.", ERROR)
