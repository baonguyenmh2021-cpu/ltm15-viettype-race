"""Player Performance Analytics view backed by GET_PERFORMANCE."""

import logging
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from tkinter import ttk

from client.features.ranking.controller import (
    DailyPerformancePoint, PerformanceSummary, RankingController, RankingError,
)
from client.ui.theme import BACKGROUND, BLUE, BLUE_LIGHT, BORDER, ERROR, MUTED, SURFACE, TEXT
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)
_VIETNAM_TZ = timezone(timedelta(hours=7))


def _default_range(days: int = 7) -> tuple[str, str]:
    today = datetime.now(_VIETNAM_TZ).date()
    return (today - timedelta(days=days - 1)).isoformat(), today.isoformat()


class PerformanceView(tk.Frame):
    """Display WPM/Accuracy performance trends across a date range."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: RankingController,
        *,
        font_family: str,
        submit: Callable,
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
    ) -> None:
        super().__init__(parent, bg=BACKGROUND)
        self._controller = controller
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False
        self._series: tuple[DailyPerformancePoint, ...] = ()

        start_d, end_d = _default_range(7)
        self.from_var = tk.StringVar(self, value=start_d)
        self.to_var = tk.StringVar(self, value=end_d)
        self.total_var = tk.StringVar(self, value="0")
        self.avg_wpm_var = tk.StringVar(self, value="—")
        self.best_wpm_var = tk.StringVar(self, value="—")
        self.avg_acc_var = tk.StringVar(self, value="—")
        self.message = tk.StringVar(self)

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        header = tk.Frame(self, bg=BACKGROUND)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        tk.Label(
            header, text="Hiệu suất cá nhân", bg=BACKGROUND, fg=TEXT,
            font=(self._family, 22, "bold"), anchor="w",
        ).pack(side="left", fill="x", expand=True)

        self._preset_buttons: list[ttk.Button] = []
        for days, label in ((7, "7 ngày"), (14, "14 ngày"), (30, "30 ngày")):
            btn = ttk.Button(
                header, text=label, style="Secondary.TButton",
                command=lambda d=days: self._apply_preset(d),
            )
            btn.pack(side="left", padx=(0, 6))
            self._preset_buttons.append(btn)

        tk.Label(header, text="Từ:", bg=BACKGROUND, fg=MUTED, font=(self._family, 9)).pack(side="left", padx=(6, 4))
        self.from_entry = ttk.Entry(header, textvariable=self.from_var, width=11, style="Endpoint.TEntry")
        self.from_entry.pack(side="left")
        tk.Label(header, text="Đến:", bg=BACKGROUND, fg=MUTED, font=(self._family, 9)).pack(side="left", padx=(6, 4))
        self.to_entry = ttk.Entry(header, textvariable=self.to_var, width=11, style="Endpoint.TEntry")
        self.to_entry.pack(side="left", padx=(0, 8))
        self.refresh_button = ttk.Button(
            header, text="Xem", style="Connect.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        cards = tk.Frame(self, bg=BACKGROUND)
        cards.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        for col in range(4):
            cards.columnconfigure(col, weight=1, uniform="perf_cards")
        for col, (title, var) in enumerate((
            ("Tổng số trận", self.total_var),
            ("WPM trung bình", self.avg_wpm_var),
            ("WPM cao nhất", self.best_wpm_var),
            ("Chính xác TB", self.avg_acc_var),
        )):
            card = tk.Frame(cards, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
            card.grid(row=0, column=col, sticky="nsew", padx=(0, 10) if col < 3 else (0, 0))
            body = tk.Frame(card, bg=SURFACE)
            body.pack(fill="both", expand=True, padx=14, pady=12)
            tk.Label(body, text=title, bg=SURFACE, fg=MUTED, font=(self._family, 9, "bold"), anchor="w").pack(fill="x")
            tk.Label(body, textvariable=var, bg=SURFACE, fg=BLUE, font=(self._family, 16, "bold"), anchor="w").pack(fill="x", pady=(4, 0))

        self.chart = tk.Canvas(
            self, height=130, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1,
        )
        self.chart.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        self.chart.bind("<Configure>", lambda _e: self._draw_chart())

        table_card = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        table_card.grid(row=3, column=0, sticky="nsew")
        table_body = tk.Frame(table_card, bg=SURFACE)
        table_body.pack(fill="both", expand=True, padx=16, pady=14)

        cols = (
            ("date", "Ngày", 120, False),
            ("races", "Số trận", 80, False),
            ("completed", "Hoàn thành", 95, False),
            ("avg_wpm", "WPM TB", 100, True),
            ("avg_acc", "Chính xác TB", 110, True),
        )
        box = tk.Frame(table_body, bg=SURFACE)
        box.pack(fill="both", expand=True)
        self.table = ttk.Treeview(
            box, columns=[c[0] for c in cols], show="headings", style="Servers.Treeview", selectmode="none",
        )
        for key, label, width, stretch in cols:
            self.table.heading(key, text=label, anchor="w")
            self.table.column(key, width=width, minwidth=width, stretch=stretch)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

        self._feedback = tk.Label(
            self, textvariable=self.message, bg=BACKGROUND, fg=MUTED, font=(self._family, 10), anchor="w",
        )
        self._feedback.grid(row=4, column=0, sticky="ew", pady=(8, 0))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for widget in (self.from_entry, self.to_entry, self.refresh_button, *self._preset_buttons):
            widget.configure(state=state)

    def _apply_preset(self, days: int) -> None:
        start_d, end_d = _default_range(days)
        self.from_var.set(start_d)
        self.to_var.set(end_d)
        self.refresh()

    def refresh(self) -> None:
        if self._busy:
            return
        from_date = self.from_var.get().strip()
        to_date = self.to_var.get().strip()
        self._set_message("Đang tải thống kê hiệu suất…")
        controller = self._controller

        def display(summary: PerformanceSummary) -> None:
            self.total_var.set(f"{summary.total_races} ({summary.completed_races} xong)")
            self.avg_wpm_var.set(f"{summary.avg_wpm:.2f}" if summary.avg_wpm is not None else "—")
            self.best_wpm_var.set(f"{summary.best_wpm:.2f}" if summary.best_wpm is not None else "—")
            self.avg_acc_var.set(f"{summary.avg_accuracy:.1f}%" if summary.avg_accuracy is not None else "—")
            self._series = summary.daily_series
            self.table.delete(*self.table.get_children())
            for pt in summary.daily_series:
                self.table.insert(
                    "", "end",
                    values=(
                        pt.date,
                        pt.races,
                        pt.completed,
                        f"{pt.avg_wpm:.2f}" if pt.avg_wpm is not None else "—",
                        f"{pt.avg_accuracy:.1f}%" if pt.avg_accuracy is not None else "—",
                    ),
                )
            self._draw_chart()
            self._set_message("" if summary.daily_series else "Không có trận nào trong khoảng thời gian này.")

        self._submit(
            lambda: controller.get_performance(from_date=from_date, to_date=to_date),
            display,
            on_error=self._failure,
        )

    def _draw_chart(self) -> None:
        self.chart.delete("all")
        width = max(self.chart.winfo_width(), 320)
        height = max(self.chart.winfo_height(), 120)
        if not self._series:
            self.chart.create_text(
                width // 2, height // 2,
                text="Biểu đồ WPM theo ngày sẽ hiển thị khi có dữ liệu.",
                fill=MUTED, font=(self._family, 10),
            )
            return
        max_wpm = max((pt.avg_wpm or 0.0) for pt in self._series)
        max_wpm = max(max_wpm, 20.0)
        left_pad, right_pad, top_pad, bottom_pad = 36, 20, 18, 24
        usable_w = max(60, width - left_pad - right_pad)
        usable_h = max(40, height - top_pad - bottom_pad)
        step = usable_w / max(1, len(self._series))
        bar_w = max(8, min(38, step * 0.55))

        for idx, pt in enumerate(self._series):
            val = pt.avg_wpm or 0.0
            bar_h = (val / max_wpm) * usable_h
            cx = left_pad + step * (idx + 0.5)
            x0, x1 = cx - bar_w / 2, cx + bar_w / 2
            y1 = height - bottom_pad
            y0 = y1 - bar_h
            self.chart.create_rectangle(
                x0, y0, x1, y1,
                fill=BLUE if pt.avg_wpm is not None else BLUE_LIGHT, outline="",
            )
            if pt.avg_wpm is not None:
                self.chart.create_text(
                    cx, max(10, y0 - 8), text=f"{val:.0f}", fill=TEXT, font=(self._family, 8),
                )
            self.chart.create_text(
                cx, height - 10, text=pt.date[5:], fill=MUTED, font=(self._family, 8),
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
            LOGGER.error("Performance query failed: %s", type(error).__name__)
            self._set_message("Không tải được thống kê hiệu suất.", ERROR)
