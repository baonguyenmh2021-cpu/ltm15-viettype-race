"""Left navigation sidebar shared across authenticated player/guest screens."""

import tkinter as tk
from collections.abc import Callable

from client.ui.theme import BLUE, BLUE_LIGHT, BORDER, MUTED, SURFACE, TEXT
from common.enums import Role


class SidebarNav(tk.Frame):
    """Fixed-width sidebar matching UI-04..UI-13 navigation layout."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        display_name: str,
        role: Role,
        font_family: str,
        on_navigate: Callable[[str], None],
        on_logout: Callable[[], None],
        on_disconnect: Callable[[], None],
    ) -> None:
        super().__init__(parent, bg=SURFACE, width=200)
        self.pack_propagate(False)
        self._family = font_family
        self._role = role
        self._on_navigate = on_navigate
        self._on_logout = on_logout
        self._on_disconnect = on_disconnect
        self._busy = False
        self._nav_locked = False
        self._active = "lobby"
        self._role_label = "Tài khoản" if role is Role.PLAYER else "Khách (Guest)"
        self._user_var = tk.StringVar(self, value=f"{display_name} · {self._role_label}")
        self._nav_buttons: dict[str, tk.Button] = {}
        self._footer_buttons: list[tk.Button] = []

        self._build(role)
        self.set_active("lobby")

    def _build(self, role: Role) -> None:
        container = tk.Frame(self, bg=SURFACE)
        container.pack(side="left", fill="both", expand=True, padx=12, pady=18)

        tk.Label(
            container, text="NGƯỜI CHƠI", bg=SURFACE, fg=MUTED,
            font=(self._family, 9, "bold"), anchor="w", padx=10,
        ).pack(fill="x", pady=(0, 4))
        tk.Label(
            container, textvariable=self._user_var, bg=SURFACE, fg=TEXT,
            font=(self._family, 9), anchor="w", padx=10,
        ).pack(fill="x", pady=(0, 12))

        items = [
            ("lobby", "Sảnh chờ", True),
            ("practice", "Luyện tập", True),
            ("online", "Trực tuyến & Chat", True),
            ("leaderboard", "Bảng xếp hạng", True),
            ("profile", "Hồ sơ", role is Role.PLAYER),
            ("history", "Lịch sử", role is Role.PLAYER),
            ("records", "Kỷ lục", role is Role.PLAYER),
            ("performance", "Hiệu suất", role is Role.PLAYER),
        ]
        for key, label, allowed in items:
            if not allowed:
                continue
            button = tk.Button(
                container,
                text=label,
                anchor="w",
                padx=12,
                pady=8,
                relief="flat",
                bd=0,
                cursor="hand2",
                font=(self._family, 10),
                command=lambda k=key: self._navigate(k),
            )
            button.pack(fill="x", pady=2)
            self._nav_buttons[key] = button

        tk.Frame(container, bg=BORDER, height=1).pack(fill="x", pady=14)

        for label, callback in (("Đăng xuất", self._logout), ("Đổi máy chủ", self._disconnect)):
            btn = tk.Button(
                container,
                text=label,
                anchor="w",
                padx=12,
                pady=7,
                relief="flat",
                bd=0,
                bg=SURFACE,
                fg=MUTED,
                activebackground=BLUE_LIGHT,
                activeforeground=TEXT,
                cursor="hand2",
                font=(self._family, 10),
                command=callback,
            )
            btn.pack(fill="x", pady=1)
            self._footer_buttons.append(btn)

        # Right border hairline
        tk.Frame(self, bg=BORDER, width=1).pack(side="right", fill="y")

    def set_display_name(self, display_name: str) -> None:
        self._user_var.set(f"{display_name} · {self._role_label}")

    def set_active(self, key: str) -> None:
        self._active = key
        for name, button in self._nav_buttons.items():
            if name == key:
                button.configure(
                    bg=BLUE_LIGHT, fg=BLUE,
                    activebackground=BLUE_LIGHT, activeforeground=BLUE,
                    font=(self._family, 10, "bold"),
                )
            else:
                button.configure(
                    bg=SURFACE, fg=TEXT,
                    activebackground=BLUE_LIGHT, activeforeground=TEXT,
                    font=(self._family, 10),
                )

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_states()

    def set_navigation_locked(self, locked: bool) -> None:
        self._nav_locked = locked
        self._sync_states()

    def _sync_states(self) -> None:
        nav_state = "disabled" if (self._busy or self._nav_locked) else "normal"
        footer_state = "disabled" if self._busy else "normal"
        for button in self._nav_buttons.values():
            button.configure(state=nav_state)
        for button in self._footer_buttons:
            button.configure(state=footer_state)

    def _navigate(self, key: str) -> None:
        if not self._busy and not self._nav_locked:
            self._on_navigate(key)

    def _logout(self) -> None:
        if not self._busy:
            self._on_logout()

    def _disconnect(self) -> None:
        if not self._busy:
            self._on_disconnect()
