"""Weekly Leaderboard view (UI-13) showing Top 3 cards and paginated rankings."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.ranking.controller import (
    LeaderboardPage, RankingController, RankingError, recent_vietnam_weeks,
)
from client.ui.theme import (
    ERROR, MUTED, configure_zebra_tags, release_widget_refs, resolve_theme_color, theme_hook,
    theme_tree_tag, theme_widget,
)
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
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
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
        self._feedback_kind = "MUTED"

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        hdr_lbl = tk.Label(
            header, text="Bảng xếp hạng tuần",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(hdr_lbl, bg="BACKGROUND", fg="TEXT")
        hdr_lbl.pack(side="left", fill="x", expand=True)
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

        podium = tk.Frame(self)
        theme_widget(podium, bg="BACKGROUND")
        podium.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        for col in range(3):
            podium.columnconfigure(col, weight=1, uniform="podium")
        rank_styles = {
            1: ("GOLD", "GOLD_BG", "★  HẠNG 1"),
            2: ("SILVER", "SILVER_BG", "HẠNG 2"),
            3: ("BRONZE", "BRONZE_BG", "HẠNG 3"),
        }
        # Visual order: Hạng 2 | Hạng 1 | Hạng 3 (matches UI-13 mockup)
        for col, rank_num in enumerate((2, 1, 3)):
            accent_tok, bg_tok, badge_label = rank_styles[rank_num]
            border_tok = accent_tok if rank_num == 1 else "BORDER"
            card = tk.Frame(
                podium,
                highlightthickness=2 if rank_num == 1 else 1,
            )
            theme_widget(card, bg=bg_tok, highlightbackground=border_tok, highlightcolor=border_tok)
            padx = (0, 10) if col < 2 else (0, 0)
            card.grid(row=0, column=col, sticky="nsew", padx=padx)
            stripe = tk.Frame(card, height=4)
            theme_widget(stripe, bg=accent_tok)
            stripe.pack(fill="x")
            inner = tk.Frame(card)
            theme_widget(inner, bg=bg_tok)
            inner.pack(fill="both", expand=True, padx=16, pady=12)
            b_lbl = tk.Label(inner, text=badge_label, font=(self._family, 9, "bold"))
            theme_widget(b_lbl, bg=bg_tok, fg=accent_tok)
            b_lbl.pack()
            name_var = tk.StringVar(self, value="—")
            wpm_var = tk.StringVar(self, value="—")
            acc_var = tk.StringVar(self, value="")
            n_lbl = tk.Label(inner, textvariable=name_var, font=(self._family, 13, "bold"))
            theme_widget(n_lbl, bg=bg_tok, fg="TEXT")
            n_lbl.pack(pady=(4, 2))
            w_lbl = tk.Label(inner, textvariable=wpm_var, font=(self._family, 18, "bold"))
            theme_widget(w_lbl, bg=bg_tok, fg="TEXT")
            w_lbl.pack()
            a_lbl = tk.Label(inner, textvariable=acc_var, font=(self._family, 10))
            theme_widget(a_lbl, bg=bg_tok, fg="MUTED")
            a_lbl.pack(pady=(2, 0))
            self._podium_vars.append((name_var, wpm_var, acc_var))

        card = tk.Frame(self, highlightthickness=1)
        theme_widget(card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        card.grid(row=2, column=0, sticky="nsew")
        body = tk.Frame(card)
        theme_widget(body, bg="SURFACE")
        body.pack(fill="both", expand=True, padx=18, pady=16)

        columns = (
            ("rank", "Hạng", 70, False),
            ("name", "Người chơi", 200, True),
            ("wpm", "WPM", 100, False),
            ("accuracy", "Accuracy", 100, False),
        )
        table_box = tk.Frame(body)
        theme_widget(table_box, bg="SURFACE")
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
        configure_zebra_tags(self.table)
        theme_tree_tag(self.table, "self", foreground="BLUE", background="BLUE_SOFT")
        scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

        footer = tk.Frame(body)
        theme_widget(footer, bg="SURFACE")
        footer.pack(fill="x", pady=(10, 0))
        self._feedback = tk.Label(
            footer, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._feedback, bg="SURFACE", fg="MUTED")
        self._feedback.pack(side="left")
        self.next_button = ttk.Button(
            footer, text="Trang sau", style="Secondary.TButton", command=lambda: self._move(1),
        )
        self.next_button.pack(side="right")
        self.previous_button = ttk.Button(
            footer, text="Trang trước", style="Secondary.TButton", command=lambda: self._move(-1),
        )
        self.previous_button.pack(side="right", padx=(8, 6))
        pg_lbl = tk.Label(footer, textvariable=self.page_label, font=(self._family, 10))
        theme_widget(pg_lbl, bg="SURFACE", fg="MUTED")
        pg_lbl.pack(side="right")

        note_lbl = tk.Label(
            self,
            text="Chỉ xét Multiplayer COMPLETED, Accuracy ≥ 80%. Tuần tính theo giờ Việt Nam (Thứ Hai – Chủ Nhật).",
            font=(self._family, 9), anchor="w",
        )
        theme_widget(note_lbl, bg="BACKGROUND", fg="MUTED")
        note_lbl.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        theme_hook(self, "refresh_theme")

    def refresh_theme(self) -> None:
        self._feedback.configure(fg=resolve_theme_color(self._feedback_kind))

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)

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
            for idx, entry in enumerate(result.entries):
                is_self = self._player_id is not None and entry.player_id == self._player_id
                name = f"{entry.display_name} (Bạn)" if is_self else entry.display_name
                row_tag = "even" if idx % 2 else "odd"
                tags = ("self",) if is_self else (row_tag,)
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
        self._feedback_kind = color
        self._feedback.configure(fg=resolve_theme_color(color))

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
