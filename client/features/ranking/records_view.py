"""Personal Records view (UI-12) showing overall and per-difficulty best WPM."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.ranking.controller import (
    PersonalRecordsSummary, RankingController, RankingError,
)
from client.ui.theme import BACKGROUND, BLUE, BLUE_LIGHT, BORDER, ERROR, HERO, MUTED, SURFACE, TEXT
from common.enums import Difficulty
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)
_DIFF_LABELS = {
    Difficulty.EASY: "EASY · Dễ",
    Difficulty.MEDIUM: "MEDIUM · Vừa",
    Difficulty.HARD: "HARD · Khó",
}


class RecordsView(tk.Frame):
    """Display personal best WPM overall and by difficulty (Accuracy >= 80%)."""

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

        self.overall_wpm = tk.StringVar(self, value="—")
        self.overall_meta = tk.StringVar(self, value="Chưa có kỷ lục đạt ngưỡng 80% Accuracy.")
        self.message = tk.StringVar(self)
        self._diff_vars: dict[Difficulty, tuple[tk.StringVar, tk.StringVar]] = {}

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)

        header = tk.Frame(self, bg=BACKGROUND)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        tk.Label(
            header, text="Kỷ lục cá nhân", bg=BACKGROUND, fg=TEXT,
            font=(self._family, 22, "bold"), anchor="w",
        ).pack(side="left", fill="x", expand=True)
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        hero = tk.Frame(self, bg=HERO, highlightbackground=BLUE_LIGHT, highlightthickness=1)
        hero.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        hero_body = tk.Frame(hero, bg=HERO)
        hero_body.pack(fill="x", padx=22, pady=18)
        tk.Label(
            hero_body, text="KỶ LỤC TỐC ĐỘ", bg=HERO, fg=MUTED,
            font=(self._family, 9, "bold"), anchor="w",
        ).pack(fill="x")
        tk.Label(
            hero_body, textvariable=self.overall_wpm, bg=HERO, fg=TEXT,
            font=(self._family, 26, "bold"), anchor="w",
        ).pack(fill="x", pady=(4, 2))
        tk.Label(
            hero_body, textvariable=self.overall_meta, bg=HERO, fg=TEXT,
            font=(self._family, 10), anchor="w",
        ).pack(fill="x")

        cards = tk.Frame(self, bg=BACKGROUND)
        cards.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        for col, level in enumerate((Difficulty.EASY, Difficulty.MEDIUM, Difficulty.HARD)):
            cards.columnconfigure(col, weight=1, uniform="rec_cards")
            card = tk.Frame(cards, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
            card.grid(row=0, column=col, sticky="nsew", padx=(0, 12) if col < 2 else (0, 0))
            inner = tk.Frame(card, bg=SURFACE)
            inner.pack(fill="both", expand=True, padx=18, pady=16)
            tk.Label(
                inner, text=_DIFF_LABELS[level], bg=SURFACE, fg=MUTED,
                font=(self._family, 9, "bold"), anchor="w",
            ).pack(fill="x")
            wpm_var = tk.StringVar(self, value="—")
            meta_var = tk.StringVar(self, value="WPM")
            tk.Label(
                inner, textvariable=wpm_var, bg=SURFACE, fg=BLUE,
                font=(self._family, 20, "bold"), anchor="w",
            ).pack(fill="x", pady=(6, 2))
            tk.Label(
                inner, textvariable=meta_var, bg=SURFACE, fg=MUTED,
                font=(self._family, 10), anchor="w",
            ).pack(fill="x")
            self._diff_vars[level] = (wpm_var, meta_var)

        self._feedback = tk.Label(
            self, textvariable=self.message, bg=BACKGROUND, fg=MUTED,
            font=(self._family, 10), anchor="w",
        )
        self._feedback.grid(row=3, column=0, sticky="ew")

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.configure(state="disabled" if busy else "normal")

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_message("Đang tải kỷ lục cá nhân…")
        controller = self._controller

        def display(summary: PersonalRecordsSummary) -> None:
            best = summary.best_wpm
            if best is None:
                self.overall_wpm.set("—")
                self.overall_meta.set("Chưa có kết quả Multiplayer đạt Accuracy ≥ 80%.")
            else:
                self.overall_wpm.set(f"{best.wpm:.2f} WPM")
                self.overall_meta.set(
                    f"{best.accuracy:.1f}% Accuracy · {best.difficulty.value} · {best.title}"
                )
            for level, (wpm_var, meta_var) in self._diff_vars.items():
                item = summary.records_by_difficulty.get(level)
                if item is None:
                    wpm_var.set("—")
                    meta_var.set("Chưa có kỷ lục")
                else:
                    wpm_var.set(f"{item.wpm:.2f} WPM")
                    meta_var.set(f"{item.accuracy:.1f}% Accuracy")
            self._set_message("")

        self._submit(controller.get_records, display, on_error=self._failure)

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
            LOGGER.error("Records query failed: %s", type(error).__name__)
            self._set_message("Không tải được kỷ lục cá nhân.", ERROR)
