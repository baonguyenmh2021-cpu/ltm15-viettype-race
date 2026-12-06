"""Player Profile view (UI-10) supporting GET_PROFILE, UPDATE_PROFILE, and CHANGE_PASSWORD."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from client.features.ranking.controller import PlayerProfile, RankingController, RankingError
from client.ui.theme import (
    ERROR, MUTED, SUCCESS, release_widget_refs, resolve_theme_color, theme_hook, theme_widget,
)
from common.error_codes import ErrorCode
from common.validators import MAX_DISPLAY_NAME_LENGTH, is_password


LOGGER = logging.getLogger(__name__)


class ProfileView(tk.Frame):
    """Account profile screen for viewing/updating display name and changing password."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: RankingController,
        *,
        font_family: str,
        submit: Callable,
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
        on_profile_updated: Callable[[PlayerProfile], None] | None = None,
    ) -> None:
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self._controller = controller
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._on_profile_updated = on_profile_updated
        self._busy = False

        self.username_var = tk.StringVar(self, value="—")
        self.display_name_var = tk.StringVar(self, value="—")
        self.edit_display_name_var = tk.StringVar(self)
        self.role_var = tk.StringVar(self, value="—")
        self.player_id_var = tk.StringVar(self, value="—")

        self.current_password_var = tk.StringVar(self)
        self.new_password_var = tk.StringVar(self)
        self.confirm_password_var = tk.StringVar(self)

        self.message = tk.StringVar(self)
        self._feedback_kind = "MUTED"

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        hdr_lbl = tk.Label(
            header, text="Hồ sơ cá nhân",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(hdr_lbl, bg="BACKGROUND", fg="TEXT")
        hdr_lbl.pack(side="left", fill="x", expand=True)
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        info_card = tk.Frame(self, highlightthickness=1)
        theme_widget(info_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        info_card.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        bar1 = tk.Frame(info_card, height=3)
        theme_widget(bar1, bg="BLUE")
        bar1.pack(fill="x")
        info_body = tk.Frame(info_card)
        theme_widget(info_body, bg="SURFACE")
        info_body.pack(fill="both", expand=True, padx=22, pady=16)

        info_hdr = tk.Label(
            info_body, text="Thông tin tài khoản",
            font=(self._family, 12, "bold"), anchor="w",
        )
        theme_widget(info_hdr, bg="SURFACE", fg="TEXT")
        info_hdr.pack(fill="x", pady=(0, 8))

        for label, var in (
            ("Tên đăng nhập", self.username_var),
            ("Tên hiển thị hiện tại", self.display_name_var),
            ("Vai trò", self.role_var),
            ("Mã tài khoản", self.player_id_var),
        ):
            row = tk.Frame(info_body)
            theme_widget(row, bg="SURFACE")
            row.pack(fill="x", pady=4)
            l_w = tk.Label(
                row, text=label,
                font=(self._family, 10, "bold"), width=20, anchor="w",
            )
            theme_widget(l_w, bg="SURFACE", fg="MUTED")
            l_w.pack(side="left")
            v_w = tk.Label(
                row, textvariable=var,
                font=(self._family, 11), anchor="w",
            )
            theme_widget(v_w, bg="SURFACE", fg="TEXT")
            v_w.pack(side="left", fill="x", expand=True)

        edit_row = tk.Frame(info_body)
        theme_widget(edit_row, bg="SURFACE")
        edit_row.pack(fill="x", pady=(12, 0))
        e_lbl = tk.Label(
            edit_row, text="Đổi tên hiển thị",
            font=(self._family, 10, "bold"), width=20, anchor="w",
        )
        theme_widget(e_lbl, bg="SURFACE", fg="MUTED")
        e_lbl.pack(side="left")
        self.display_name_entry = ttk.Entry(
            edit_row, textvariable=self.edit_display_name_var, style="Endpoint.TEntry",
        )
        self.display_name_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.display_name_entry.bind("<Return>", lambda _: self._save_profile())
        self.save_profile_button = ttk.Button(
            edit_row, text="Lưu tên hiển thị", style="Connect.TButton", command=self._save_profile,
        )
        self.save_profile_button.pack(side="right")

        pw_card = tk.Frame(self, highlightthickness=1)
        theme_widget(pw_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        pw_card.grid(row=2, column=0, sticky="ew")
        bar2 = tk.Frame(pw_card, height=3)
        theme_widget(bar2, bg="PURPLE")
        bar2.pack(fill="x")
        pw_body = tk.Frame(pw_card)
        theme_widget(pw_body, bg="SURFACE")
        pw_body.pack(fill="both", expand=True, padx=22, pady=16)

        pw_hdr = tk.Label(
            pw_body, text="Đổi mật khẩu",
            font=(self._family, 12, "bold"), anchor="w",
        )
        theme_widget(pw_hdr, bg="SURFACE", fg="TEXT")
        pw_hdr.pack(fill="x", pady=(0, 8))

        self._password_entries: list[ttk.Entry] = []
        for label, var in (
            ("Mật khẩu hiện tại", self.current_password_var),
            ("Mật khẩu mới", self.new_password_var),
            ("Xác nhận mật khẩu mới", self.confirm_password_var),
        ):
            row = tk.Frame(pw_body)
            theme_widget(row, bg="SURFACE")
            row.pack(fill="x", pady=5)
            p_lbl = tk.Label(
                row, text=label,
                font=(self._family, 10, "bold"), width=20, anchor="w",
            )
            theme_widget(p_lbl, bg="SURFACE", fg="MUTED")
            p_lbl.pack(side="left")
            entry = ttk.Entry(row, textvariable=var, style="Endpoint.TEntry", show="•")
            entry.pack(side="left", fill="x", expand=True)
            self._password_entries.append(entry)
        self._password_entries[-1].bind("<Return>", lambda _: self._change_password())

        pw_actions = tk.Frame(pw_body)
        theme_widget(pw_actions, bg="SURFACE")
        pw_actions.pack(fill="x", pady=(10, 0))
        self.change_password_button = ttk.Button(
            pw_actions, text="Đổi mật khẩu", style="Secondary.TButton", command=self._change_password,
        )
        self.change_password_button.pack(side="right")

        self._feedback = tk.Label(
            self, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._feedback, bg="BACKGROUND", fg="MUTED")
        self._feedback.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        theme_hook(self, "refresh_theme")

    def refresh_theme(self) -> None:
        self._feedback.configure(fg=resolve_theme_color(self._feedback_kind))

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for widget in (
            self.refresh_button,
            self.display_name_entry,
            self.save_profile_button,
            *self._password_entries,
            self.change_password_button,
        ):
            widget.configure(state=state)

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_message("Đang tải hồ sơ…")
        controller = self._controller

        def display(profile: PlayerProfile) -> None:
            self._apply_profile(profile)
            self._set_message("")

        self._submit(controller.get_profile, display, on_error=self._failure)

    def _apply_profile(self, profile: PlayerProfile) -> None:
        self.username_var.set(profile.username)
        self.display_name_var.set(profile.display_name)
        self.edit_display_name_var.set(profile.display_name)
        self.role_var.set("Người chơi (PLAYER)" if profile.role.value == "PLAYER" else profile.role.value)
        self.player_id_var.set(f"#{profile.player_id}")

    def _save_profile(self) -> None:
        if self._busy:
            return
        new_name = self.edit_display_name_var.get().strip()
        if not new_name or len(new_name) > MAX_DISPLAY_NAME_LENGTH:
            self._set_message(
                f"Tên hiển thị phải từ 1 đến {MAX_DISPLAY_NAME_LENGTH} ký tự.",
                ERROR,
            )
            return
        self._set_message("Đang lưu tên hiển thị…")
        controller = self._controller

        def on_saved(profile: PlayerProfile) -> None:
            self._apply_profile(profile)
            if self._on_profile_updated is not None:
                self._on_profile_updated(profile)
            self._set_message("Đã cập nhật tên hiển thị thành công.", SUCCESS)

        self._submit(lambda: controller.update_profile(new_name), on_saved, on_error=self._failure)

    def _change_password(self) -> None:
        if self._busy:
            return
        current_pw = self.current_password_var.get()
        new_pw = self.new_password_var.get()
        confirm_pw = self.confirm_password_var.get()
        if not current_pw or not new_pw or not confirm_pw:
            self._set_message("Vui lòng nhập đầy đủ cả 3 ô mật khẩu.", ERROR)
            return
        if not is_password(new_pw):
            self._set_message("Mật khẩu mới từ 1 đến 128 ký tự và không chứa ký tự điều khiển.", ERROR)
            return
        if new_pw != confirm_pw:
            self._set_message("Xác nhận mật khẩu mới chưa khớp.", ERROR)
            return
        if new_pw == current_pw:
            self._set_message("Mật khẩu mới phải khác mật khẩu hiện tại.", ERROR)
            return

        self._set_message("Đang đổi mật khẩu…")
        controller = self._controller

        def on_changed(_: None) -> None:
            self.current_password_var.set("")
            self.new_password_var.set("")
            self.confirm_password_var.set("")
            self._set_message("Đổi mật khẩu thành công.", SUCCESS)

        self._submit(
            lambda: controller.change_password(current_pw, new_pw),
            on_changed,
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
            LOGGER.error("Profile operation failed: %s", type(error).__name__)
            self._set_message("Không hoàn tất được thao tác hồ sơ.", ERROR)
