"""Player Profile view (UI-10) backed by GET_PROFILE."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.ranking.controller import PlayerProfile, RankingController, RankingError
from client.ui.theme import BACKGROUND, BORDER, ERROR, MUTED, SURFACE, TEXT
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)


class ProfileView(tk.Frame):
    """Read-only account profile screen for authenticated Players."""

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

        self.username_var = tk.StringVar(self, value="—")
        self.display_name_var = tk.StringVar(self, value="—")
        self.role_var = tk.StringVar(self, value="—")
        self.player_id_var = tk.StringVar(self, value="—")
        self.message = tk.StringVar(self)

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)

        header = tk.Frame(self, bg=BACKGROUND)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        tk.Label(
            header, text="Hồ sơ cá nhân", bg=BACKGROUND, fg=TEXT,
            font=(self._family, 22, "bold"), anchor="w",
        ).pack(side="left", fill="x", expand=True)
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        card = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        card.grid(row=1, column=0, sticky="ew")
        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=22, pady=20)

        for label, var in (
            ("Tên đăng nhập", self.username_var),
            ("Tên hiển thị", self.display_name_var),
            ("Vai trò", self.role_var),
            ("Mã tài khoản", self.player_id_var),
        ):
            row = tk.Frame(body, bg=SURFACE)
            row.pack(fill="x", pady=6)
            tk.Label(
                row, text=label, bg=SURFACE, fg=MUTED,
                font=(self._family, 10, "bold"), width=18, anchor="w",
            ).pack(side="left")
            tk.Label(
                row, textvariable=var, bg=SURFACE, fg=TEXT,
                font=(self._family, 11), anchor="w",
            ).pack(side="left", fill="x", expand=True)

        self._feedback = tk.Label(
            self, textvariable=self.message, bg=BACKGROUND, fg=MUTED,
            font=(self._family, 10), anchor="w",
        )
        self._feedback.grid(row=2, column=0, sticky="ew", pady=(10, 0))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.configure(state="disabled" if busy else "normal")

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_message("Đang tải hồ sơ…")
        controller = self._controller

        def display(profile: PlayerProfile) -> None:
            self.username_var.set(profile.username)
            self.display_name_var.set(profile.display_name)
            self.role_var.set("Người chơi (PLAYER)" if profile.role.value == "PLAYER" else profile.role.value)
            self.player_id_var.set(f"#{profile.player_id}")
            self._set_message("")

        self._submit(controller.get_profile, display, on_error=self._failure)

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
            LOGGER.error("Profile query failed: %s", type(error).__name__)
            self._set_message("Không tải được hồ sơ cá nhân.", ERROR)
