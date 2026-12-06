"""Left navigation sidebar shared across authenticated player/guest screens."""

import tkinter as tk
from collections.abc import Callable

from client.ui.theme import get_palette, release_widget_refs, theme_hook, theme_widget
from common.enums import Role


_NAV_ICONS: dict[str, str] = {
    "lobby": "◈",
    "practice": "⌨",
    "online": "✉",
    "leaderboard": "★",
    "profile": "☺",
    "history": "◷",
    "records": "✦",
    "performance": "▤",
}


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
        super().__init__(parent, width=224, highlightthickness=1)
        theme_widget(self, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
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
        self._name_var = tk.StringVar(self, value=display_name)
        self._nav_buttons: dict[str, tk.Button] = {}
        self._nav_bars: dict[str, tk.Frame] = {}
        self._footer_buttons: list[tk.Button] = []

        self._build(display_name, role)
        theme_hook(self, "refresh_theme")
        self.set_active("lobby")

    def _build(self, display_name: str, role: Role) -> None:
        p = get_palette()
        container = tk.Frame(self)
        theme_widget(container, bg="SURFACE")
        container.pack(fill="both", expand=True, padx=14, pady=16)

        # User profile summary card at top of sidebar
        profile_card = tk.Frame(container, highlightthickness=1)
        theme_widget(profile_card, bg="SURFACE_ALT", highlightbackground="BORDER", highlightcolor="BORDER")
        profile_card.pack(fill="x", pady=(0, 16))
        profile_inner = tk.Frame(profile_card)
        theme_widget(profile_inner, bg="SURFACE_ALT")
        profile_inner.pack(fill="x", padx=10, pady=10)

        avatar_bg = p.BLUE if role is Role.PLAYER else p.PURPLE
        self._avatar = tk.Canvas(
            profile_inner, width=36, height=36, highlightthickness=0,
        )
        theme_widget(self._avatar, bg="SURFACE_ALT")
        self._avatar.pack(side="left", padx=(0, 10))
        self._avatar_oval = self._avatar.create_oval(2, 2, 34, 34, fill=avatar_bg, outline="")
        initial = (display_name.strip()[:1] or "?").upper()
        self._avatar_text = self._avatar.create_text(
            18, 18, text=initial, fill="#FFFFFF", font=(self._family, 12, "bold"),
        )

        user_meta = tk.Frame(profile_inner)
        theme_widget(user_meta, bg="SURFACE_ALT")
        user_meta.pack(side="left", fill="x", expand=True)
        name_lbl = tk.Label(
            user_meta, textvariable=self._name_var,
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(name_lbl, bg="SURFACE_ALT", fg="TEXT")
        name_lbl.pack(fill="x")

        self._role_badge = tk.Label(
            user_meta, text=self._role_label,
            font=(self._family, 8, "bold"), padx=6, pady=1, anchor="w",
        )
        if role is Role.PLAYER:
            theme_widget(self._role_badge, bg="BLUE_LIGHT", fg="BLUE")
        else:
            theme_widget(self._role_badge, bg="PURPLE_BG", fg="PURPLE")
        self._role_badge.pack(anchor="w", pady=(3, 0))

        nav_heading = tk.Label(
            container, text="ĐIỀU HƯỚNG",
            font=(self._family, 8, "bold"), anchor="w", padx=6,
        )
        theme_widget(nav_heading, bg="SURFACE", fg="MUTED")
        nav_heading.pack(fill="x", pady=(0, 6))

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
            row = tk.Frame(container)
            theme_widget(row, bg="SURFACE")
            row.pack(fill="x", pady=2)
            bar = tk.Frame(row, bg=p.SURFACE, width=3)
            bar.pack(side="left", fill="y")
            icon = _NAV_ICONS.get(key, "•")
            button = tk.Button(
                row,
                text=f" {icon}   {label}",
                anchor="w",
                padx=10,
                pady=8,
                relief="flat",
                bd=0,
                cursor="hand2",
                font=(self._family, 10),
                command=lambda k=key: self._navigate(k),
            )
            button.pack(side="left", fill="x", expand=True)
            button.bind("<Enter>", lambda _e, k=key: self._on_hover(k, True))
            button.bind("<Leave>", lambda _e, k=key: self._on_hover(k, False))
            self._nav_buttons[key] = button
            self._nav_bars[key] = bar

        spacer = tk.Frame(container)
        theme_widget(spacer, bg="SURFACE")
        spacer.pack(fill="both", expand=True)
        divider = tk.Frame(container, height=1)
        theme_widget(divider, bg="BORDER")
        divider.pack(fill="x", pady=(10, 10))

        for label, callback in (("↪  Đăng xuất", self._logout), ("⇄  Đổi máy chủ", self._disconnect)):
            btn = tk.Button(
                container,
                text=label,
                anchor="w",
                padx=12,
                pady=7,
                relief="flat",
                bd=0,
                cursor="hand2",
                font=(self._family, 10),
                command=callback,
            )
            theme_widget(btn, bg="SURFACE", fg="MUTED", activebackground="BLUE_SOFT", activeforeground="TEXT")
            btn.pack(fill="x", pady=2)
            btn.bind("<Enter>", lambda _e, b=btn: self._on_footer_hover(b, True))
            btn.bind("<Leave>", lambda _e, b=btn: self._on_footer_hover(b, False))
            self._footer_buttons.append(btn)

    def refresh_theme(self) -> None:
        p = get_palette()
        avatar_bg = p.BLUE if self._role is Role.PLAYER else p.PURPLE
        self._avatar.itemconfigure(self._avatar_oval, fill=avatar_bg)
        self.set_active(self._active)

    def _on_hover(self, key: str, entered: bool) -> None:
        button = self._nav_buttons.get(key)
        if button is None or key == self._active or str(button.cget("state")) == "disabled":
            return
        p = get_palette()
        button.configure(bg=p.SURFACE_ALT if entered else p.SURFACE)

    def _on_footer_hover(self, button: tk.Button, entered: bool) -> None:
        p = get_palette()
        if entered and str(button.cget("state")) == "normal":
            button.configure(bg=p.SURFACE_ALT, fg=p.TEXT)
        else:
            button.configure(bg=p.SURFACE, fg=p.MUTED)

    def set_display_name(self, display_name: str) -> None:
        self._user_var.set(f"{display_name} · {self._role_label}")
        self._name_var.set(display_name)
        initial = (display_name.strip()[:1] or "?").upper()
        self._avatar.itemconfigure(self._avatar_text, text=initial)

    def set_active(self, key: str) -> None:
        self._active = key
        p = get_palette()
        for name, button in self._nav_buttons.items():
            bar = self._nav_bars.get(name)
            if name == key:
                button.configure(
                    bg=p.BLUE_SOFT, fg=p.BLUE,
                    activebackground=p.BLUE_LIGHT, activeforeground=p.BLUE,
                    font=(self._family, 10, "bold"),
                )
                if bar is not None:
                    bar.configure(bg=p.BLUE)
            else:
                button.configure(
                    bg=p.SURFACE, fg=p.TEXT,
                    activebackground=p.BLUE_SOFT, activeforeground=p.TEXT,
                    font=(self._family, 10),
                )
                if bar is not None:
                    bar.configure(bg=p.SURFACE)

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

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)
