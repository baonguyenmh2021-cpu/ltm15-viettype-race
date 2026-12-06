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
        self._active = "lobby"
        self._nav_buttons: dict[str, tk.Button] = {}
        self._footer_buttons: list[tk.Button] = []

        self._build(display_name, role)
        self.set_active("lobby")

    def _build(self, display_name: str, role: Role) -> None:
        container = tk.Frame(self, bg=SURFACE)
        container.pack(side="left", fill="both", expand=True, padx=12, pady=18)

        tk.Label(
            container, text="NGƯỜI CHƠI", bg=SURFACE, fg=MUTED,
            font=(self._family, 9, "bold"), anchor="w", padx=10,
        ).pack(fill="x", pady=(0, 4))
        role_label = "Tài khoản" if role is Role.PLAYER else "Khách (Guest)"
        tk.Label(
            container, text=f"{display_name} · {role_label}", bg=SURFACE, fg=TEXT,
            font=(self._family, 9), anchor="w", padx=10,
        ).pack(fill="x", pady=(0, 12))

        items = [
            ("lobby", "Sảnh chờ", True),
            ("leaderboard", "Bảng xếp hạng", True),
            ("profile", "Hồ sơ", role is Role.PLAYER),
            ("history", "Lịch sử", role is Role.PLAYER),
            ("records", "Kỷ lục", role is Role.PLAYER),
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
        state = "disabled" if busy else "normal"
        for button in (*self._nav_buttons.values(), *self._footer_buttons):
            button.configure(state=state)

    def _navigate(self, key: str) -> None:
        if not self._busy:
            self._on_navigate(key)

    def _logout(self) -> None:
        if not self._busy:
            self._on_logout()

    def _disconnect(self) -> None:
        if not self._busy:
            self._on_disconnect()
