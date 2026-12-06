"""Tkinter implementation of UI-01, the server Connection screen."""

from dataclasses import replace
import logging
import tkinter as tk
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from tkinter import font, ttk

from client.features.admin.controller import AdminController
from client.features.admin.view import AdminView
from client.features.auth.controller import AuthController, AuthError, AuthIdentity
from client.features.auth.view import AuthView
from client.features.chat.controller import (
    ChatController, ChatError, parse_online_users, parse_private_chat, parse_room_chat,
)
from client.features.chat.online_view import OnlineChatView
from client.features.connection.controller import ConnectionController, ConnectionInfo
from client.features.lobby.controller import (
    LobbyController, LobbyError, parse_race_progress, parse_race_result,
)
from client.features.lobby.view import LobbyView
from client.features.practice.controller import PracticeController
from client.features.practice.view import PracticeView
from client.features.profile.view import ProfileView
from client.features.race.result_view import ResultView
from client.features.race.view import RaceView
from client.features.ranking.controller import PlayerProfile, RankingController
from client.features.ranking.history_view import HistoryView
from client.features.ranking.leaderboard_view import LeaderboardView
from client.features.ranking.performance_view import PerformanceView
from client.features.ranking.records_view import RecordsView
from client.features.room.view import RoomView
from client.network.client_session import HandshakeError
from client.network.udp_discovery import DiscoveredServer
from client.ui.sidebar import SidebarNav
from client.ui.theme import BACKGROUND, BLUE, BLUE_HOVER, BLUE_LIGHT, BORDER, ERROR, HERO, MUTED, SUCCESS, SURFACE, TEXT
from common.commands import ServerMessage
from common.constants import PROTOCOL_VERSION
from common.enums import Difficulty, Role, RoomState
from common.error_codes import ErrorCode
from common.models import RaceResultItem, RoomSnapshot
from common.protocol import DecodedMessage


LOGGER = logging.getLogger(__name__)


class ConnectionView:
    def __init__(self, root: tk.Tk, controller: ConnectionController, *, default_port: int) -> None:
        self.root = root
        self.controller = controller
        self._result: ConnectionInfo | None = None
        self._auth_view: AuthView | None = None
        self._admin_view: AdminView | None = None
        self._workspace_frame: tk.Frame | None = None
        self._sidebar: SidebarNav | None = None
        self._lobby_view: LobbyView | None = None
        self._lobby_controller: LobbyController | None = None
        self._ranking_controller: RankingController | None = None
        self._practice_controller: PracticeController | None = None
        self._chat_controller: ChatController | None = None
        self._practice_view: PracticeView | None = None
        self._online_view: OnlineChatView | None = None
        self._leaderboard_view: LeaderboardView | None = None
        self._records_view: RecordsView | None = None
        self._performance_view: PerformanceView | None = None
        self._history_view: HistoryView | None = None
        self._profile_view: ProfileView | None = None
        self._active_tab = "lobby"
        self._identity: AuthIdentity | None = None
        self._room_view: RoomView | None = None
        self._race_view: RaceView | None = None
        self._result_view: ResultView | None = None
        self._servers: dict[str, DiscoveredServer] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="connection-ui")
        self._task: Future[object] | None = None
        self._on_complete: Callable[[], None] | None = None
        self._closing_task: Future[None] | None = None

        root.title("VietType Race")
        root.geometry("1280x800")
        root.minsize(960, 640)
        root.configure(bg=BACKGROUND)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        available_fonts = font.families(root)
        self._family = ("Segoe UI" if "Segoe UI" in available_fonts
                        else font.nametofont("TkDefaultFont").actual("family"))
        self._setup_styles()

        self.host = tk.StringVar(root, value="127.0.0.1")
        self.port = tk.StringVar(root, value=str(default_port))
        self.discovery_status = tk.StringVar(root, value="Chưa tìm máy chủ.")
        self.status = tk.StringVar(root, value="Chưa kết nối")
        self._build_header()
        self._build_content()
        self._build_footer()
        self._sync_controls()
        self.host_entry.focus_set()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(75, self._tick)

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Connect.TButton", background=BLUE, foreground=SURFACE,
                        font=(self._family, 11, "bold"), padding=(14, 8),
                        bordercolor=BLUE, focuscolor=BLUE_LIGHT)
        style.map("Connect.TButton", background=[("disabled", BORDER), ("active", BLUE_HOVER)],
                  foreground=[("disabled", MUTED)])
        style.configure("Secondary.TButton", background=SURFACE, foreground=TEXT,
                        font=(self._family, 10, "bold"), padding=(10, 6),
                        bordercolor=BORDER, focuscolor=BLUE_LIGHT)
        style.map("Secondary.TButton", background=[("active", BLUE_LIGHT)],
                  foreground=[("disabled", MUTED)])
        style.configure("Endpoint.TEntry", fieldbackground=SURFACE, foreground=TEXT,
                        bordercolor=BORDER, padding=7, insertcolor=TEXT, lightcolor=SURFACE,
                        darkcolor=SURFACE)
        style.map("Endpoint.TEntry", bordercolor=[("focus", BLUE)],
                  fieldbackground=[("disabled", BACKGROUND)])
        style.configure("Servers.Treeview", background=SURFACE, fieldbackground=SURFACE,
                        foreground=TEXT, bordercolor=BORDER, rowheight=27,
                        font=(self._family, 10))
        style.configure("Servers.Treeview.Heading", background=BACKGROUND, foreground=MUTED,
                        font=(self._family, 10, "bold"), padding=4, relief="flat",
                        bordercolor=BORDER, darkcolor=BORDER, lightcolor=BACKGROUND)
        style.map("Servers.Treeview", background=[("selected", BLUE_LIGHT)],
                  foreground=[("selected", TEXT)])

    def _label(self, parent, text="", *, size=11, color=TEXT, bg=SURFACE, bold=False, **options):
        weight = "bold" if bold else "normal"
        return tk.Label(parent, text=text, font=(self._family, size, weight), bg=bg,
                        fg=color, anchor="w", justify="left", **options)

    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=SURFACE, height=64)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        badge = tk.Canvas(header, width=38, height=36, highlightthickness=0, bg=BLUE)
        badge.pack(side="left", padx=(26, 12), pady=14)
        badge.create_rectangle(8, 11, 30, 25, outline=SURFACE, width=2)
        for y in (15, 19):
            for x in (12, 17, 22, 27):
                badge.create_line(x, y, x + 1, y, fill=SURFACE, width=2)
        badge.create_line(14, 22, 24, 22, fill=SURFACE, width=2)
        self._label(header, "VietType", size=16, bold=True).pack(side="left")
        self._label(header, "Race", size=16, bold=True, color=BLUE).pack(side="left", padx=5)

    def _build_content(self) -> None:
        body = self._connection_body = tk.Frame(self.root, bg=BACKGROUND)
        body.grid(row=1, column=0, sticky="nsew", padx=44, pady=22)
        body.columnconfigure(0, weight=4, uniform="card")
        body.columnconfigure(1, weight=5, uniform="card")
        body.rowconfigure(0, weight=1)
        self._build_hero(body)
        self._panel = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightcolor=BORDER,
                               highlightthickness=1)
        self._panel.grid(row=0, column=1, sticky="nsew")
        form = self._connection_form = tk.Frame(self._panel, bg=SURFACE)
        form.pack(fill="both", expand=True, padx=24, pady=20)
        self._label(form, "Kết nối máy chủ", size=22, bold=True).pack(fill="x")
        self._label(form, "Tìm trong mạng LAN hoặc nhập địa chỉ trực tiếp.", color=MUTED).pack(
            fill="x", pady=(4, 14),
        )
        self._build_discovery(form)
        tk.Frame(form, bg=BORDER, height=1).pack(fill="x", pady=(12, 10))
        self._build_address_form(form)

    def _build_hero(self, parent: tk.Frame) -> None:
        hero = tk.Frame(parent, bg=HERO, highlightbackground=BLUE_LIGHT, highlightthickness=1)
        hero.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        intro = tk.Frame(hero, bg=HERO)
        intro.place(relx=0, rely=0.5, relwidth=1, anchor="w")
        content = tk.Frame(intro, bg=HERO)
        content.pack(fill="x", padx=24)
        self._label(content, "Gõ tiếng Việt.", size=28, bg=HERO, bold=True).pack(fill="x")
        self._label(content, "Đua tốc độ.", size=28, bg=HERO, color=BLUE, bold=True).pack(fill="x")
        self._label(content, "Đua gõ phím cùng bạn bè qua mạng LAN.", size=10, bg=HERO,
                    color=MUTED, wraplength=280).pack(fill="x", pady=(9, 22))
        track = tk.Canvas(content, height=124, bg=HERO, highlightthickness=0)
        track.pack(fill="x")
        track.bind("<Configure>", lambda event: self._draw_track(track, event.width))

    @staticmethod
    def _draw_track(canvas: tk.Canvas, width: int) -> None:
        canvas.delete("all")
        finish = width - 14
        for index, (progress, color) in enumerate(((0.35, BLUE), (0.63, "#C86A12"),
                                                   (0.49, "#8052C0"))):
            y = 22 + 40 * index
            canvas.create_rectangle(0, y - 12, width, y + 12, fill="#D6E1F4", outline="")
            canvas.create_line(0, y, finish, y, fill=SURFACE, dash=(6, 4), width=2)
            for row in range(6):
                for col in range(3):
                    x = finish + col * 4
                    top = y - 12 + row * 4
                    fill = TEXT if (row + col) % 2 else SURFACE
                    canvas.create_rectangle(x, top, x + 4, top + 4, fill=fill, outline="")
            x = progress * (finish - 24)
            canvas.create_rectangle(x, y - 9, x + 28, y + 9, fill=color, outline="")
            canvas.create_rectangle(x + 10, y - 5, x + 20, y + 5, fill=SURFACE, outline="")

    def _build_discovery(self, parent: tk.Frame) -> None:
        toolbar = tk.Frame(parent, bg=SURFACE)
        toolbar.pack(fill="x", pady=(0, 8))
        self.search_button = ttk.Button(toolbar, text="Tìm máy chủ tự động",
                                        style="Secondary.TButton", command=self._discover)
        self.search_button.pack(side="left")
        self._label(toolbar, f"UDP {self.controller.udp_port}", size=9, color=MUTED).pack(
            side="left", padx=10,
        )
        results = tk.Frame(parent, bg=SURFACE)
        results.pack(fill="x")
        self.server_list = ttk.Treeview(results, columns=("name", "host", "port"), show="headings",
                                        style="Servers.Treeview", height=3, selectmode="browse")
        for name, label, width, stretch in (("name", "Máy chủ", 170, True),
                                            ("host", "IPv4", 118, False),
                                            ("port", "TCP", 58, False)):
            self.server_list.heading(name, text=label, anchor="w")
            self.server_list.column(name, width=width, minwidth=width, stretch=stretch)
        scrollbar = ttk.Scrollbar(results, orient="vertical", command=self.server_list.yview)
        self.server_list.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.server_list.pack(side="left", fill="x", expand=True)
        self.server_list.bind("<<TreeviewSelect>>", lambda _: self._sync_controls())
        self.server_list.bind("<Double-1>", lambda _: self._select_server())
        actions = tk.Frame(parent, bg=SURFACE)
        actions.pack(fill="x", pady=(7, 0))
        self._label(actions, textvariable=self.discovery_status, size=9, color=MUTED).pack(side="left")
        self.select_button = ttk.Button(actions, text="Chọn máy chủ", style="Secondary.TButton",
                                         command=self._select_server)
        self.select_button.pack(side="right")

    def _build_address_form(self, parent: tk.Frame) -> None:
        fields = tk.Frame(parent, bg=SURFACE)
        fields.pack(fill="x")
        fields.columnconfigure(0, weight=1)
        self._label(fields, "Địa chỉ IPv4", size=10, bold=True).grid(row=0, column=0, sticky="w")
        self._label(fields, "Cổng TCP", size=10, bold=True).grid(row=0, column=1, sticky="w", padx=(12, 0))
        self.host_entry = ttk.Entry(fields, textvariable=self.host, style="Endpoint.TEntry",
                                    font=(self._family, 11), width=14)
        self.port_entry = ttk.Entry(fields, textvariable=self.port, style="Endpoint.TEntry",
                                    font=(self._family, 11), width=8)
        self.host_entry.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.port_entry.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=(4, 0))
        for entry in (self.host_entry, self.port_entry):
            entry.bind("<Return>", lambda _: self._toggle_connection())
        self.connect_button = ttk.Button(parent, text="Kết nối", style="Connect.TButton",
                                         command=self._toggle_connection)
        self.connect_button.pack(anchor="w", pady=(12, 0))

    def _build_footer(self) -> None:
        footer = tk.Frame(self.root, bg=SURFACE, height=34)
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_propagate(False)
        self._status_label = self._label(footer, textvariable=self.status, size=10, color=MUTED)
        self._status_label.pack(side="left", padx=24, fill="y")
        self._label(footer, f"VTRP {PROTOCOL_VERSION}", size=9, color=MUTED).pack(
            side="right", padx=24, fill="y",
        )

    def _set_status(self, message: str, color: str = MUTED) -> None:
        self.status.set(message)
        self._status_label.configure(fg=color)

    def _sync_controls(self) -> None:
        busy = self._task is not None or self._closing_task is not None
        can_edit = not busy and self._result is None
        for control in (self.search_button, self.host_entry, self.port_entry):
            control.configure(state="normal" if can_edit else "disabled")
        selected = can_edit and bool(self.server_list.selection())
        self.select_button.configure(state="normal" if selected else "disabled")
        self.connect_button.configure(state="disabled" if busy else "normal",
                                      text="Ngắt kết nối" if self._result else "Kết nối")
        if self._auth_view is not None:
            self._auth_view.set_busy(busy)
        if self._admin_view is not None:
            self._admin_view.set_busy(busy)
        if self._sidebar is not None:
            self._sidebar.set_busy(busy)
        if self._lobby_view is not None:
            self._lobby_view.set_busy(busy)
        if self._practice_view is not None:
            self._practice_view.set_busy(busy)
        if self._online_view is not None:
            self._online_view.set_busy(busy)
        if self._leaderboard_view is not None:
            self._leaderboard_view.set_busy(busy)
        if self._records_view is not None:
            self._records_view.set_busy(busy)
        if self._performance_view is not None:
            self._performance_view.set_busy(busy)
        if self._history_view is not None:
            self._history_view.set_busy(busy)
        if self._profile_view is not None:
            self._profile_view.set_busy(busy)
        if self._room_view is not None:
            self._room_view.set_busy(busy)
        if self._race_view is not None:
            self._race_view.set_busy(busy)
        if self._result_view is not None:
            self._result_view.set_busy(busy)

    def _submit[T](self, action: Callable[[], T], on_success: Callable[[T], None], *,
                   on_error: Callable[[Exception], None] | None = None) -> None:
        future = self._executor.submit(action)

        def complete() -> None:
            try:
                on_success(future.result())
            except Exception as error:
                (on_error or self._handle_error)(error)

        self._task = future
        self._on_complete = complete
        self._sync_controls()

    def _discover(self) -> None:
        if self._task is not None or self._closing_task is not None or self._result is not None:
            return
        self.discovery_status.set("Đang tìm máy chủ…")
        self._submit(self.controller.discover, self._show_servers, on_error=self._discovery_failed)

    def _show_servers(self, servers: tuple[DiscoveredServer, ...]) -> None:
        self.server_list.delete(*self.server_list.get_children())
        self._servers.clear()
        for server in servers:
            item = self.server_list.insert("", "end", values=(server.server_name, server.host,
                                                               server.tcp_port))
            self._servers[item] = server
        if servers:
            self.discovery_status.set(f"Tìm thấy {len(servers)} máy chủ.")
            self.server_list.selection_set(next(iter(self._servers)))
        else:
            self.discovery_status.set("Không tìm thấy. Hãy nhập IPv4.")

    def _discovery_failed(self, error: Exception) -> None:
        LOGGER.warning("UDP discovery failed: %s", type(error).__name__)
        self.discovery_status.set("Tìm máy chủ thất bại. Hãy nhập IPv4.")

    def _select_server(self) -> None:
        if self._task is not None or self._closing_task is not None or self._result is not None:
            return
        selected = self.server_list.selection()
        if selected:
            server = self._servers[selected[0]]
            self.host.set(server.host)
            self.port.set(str(server.tcp_port))
            self._set_status("Chưa kết nối")
            self.connect_button.focus_set()

    def _toggle_connection(self) -> None:
        if self._task is not None or self._closing_task is not None:
            return
        if self._result is not None:
            self._disconnect("Đã ngắt kết nối")
            return
        host, port = self.host.get(), self.port.get()
        self._set_status(f"Đang kết nối đến {host.strip()}:{port.strip()}…")
        self._submit(lambda: self.controller.connect(host, port), self._show_connected)

    def _show_connected(self, info: ConnectionInfo) -> None:
        session = self.controller.session
        if session is None or not session.is_ready:
            self._disconnect("Kết nối với máy chủ đã bị ngắt.", ERROR)
            return
        self._result = info
        self._set_status(f"Đã kết nối  ·  {info.host}:{info.port}", SUCCESS)
        self._auth_view = AuthView(
            self._panel, AuthController(session), font_family=self._family, submit=self._submit,
            on_leave=self._leave_auth, on_authenticated=self._show_lobby,
        )
        self._connection_form.pack_forget()
        self._auth_view.pack(fill="both", expand=True, padx=24, pady=20)

    def _show_lobby(self, identity: AuthIdentity) -> None:
        session = self.controller.session
        if session is None or not session.is_ready:
            self._disconnect("Kết nối với máy chủ đã bị ngắt.", ERROR)
            return
        self._identity = identity
        if identity.role is Role.ADMIN:
            self._admin_view = AdminView(
                self.root,
                AdminController(session),
                display_name=identity.display_name,
                font_family=self._family,
                submit=self._submit,
                on_logout=self._sidebar_logout,
                on_disconnect=self._sidebar_disconnect,
                on_login_screen=self._show_login_again,
                on_leave=self._leave_auth,
            )
            self._connection_body.grid_remove()
            self._admin_view.grid(row=1, column=0, sticky="nsew", padx=28, pady=22)
            self._admin_view.refresh()
            return
        self._lobby_controller = LobbyController(session)
        self._ranking_controller = RankingController(session)
        self._practice_controller = PracticeController(session)
        self._chat_controller = ChatController(session)
        self._workspace_frame = tk.Frame(self.root, bg=BACKGROUND)
        self._workspace_frame.grid_columnconfigure(0, weight=0)
        self._workspace_frame.grid_columnconfigure(1, weight=1)
        self._workspace_frame.grid_rowconfigure(0, weight=1)
        self._sidebar = SidebarNav(
            self._workspace_frame,
            display_name=identity.display_name,
            role=identity.role,
            font_family=self._family,
            on_navigate=self._switch_workspace_tab,
            on_logout=self._sidebar_logout,
            on_disconnect=self._sidebar_disconnect,
        )
        self._sidebar.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        self._online_view = OnlineChatView(
            self._workspace_frame,
            self._chat_controller,
            identity_id=identity.session_id,
            font_family=self._family,
            submit=self._submit,
            on_login_screen=self._show_login_again,
            on_leave=self._leave_auth,
        )
        self._lobby_view = LobbyView(
            self._workspace_frame, self._lobby_controller, display_name=identity.display_name,
            font_family=self._family, submit=self._submit, logout=self._auth_view.controller.logout,
            on_login_screen=self._show_login_again, on_leave=self._leave_auth,
            on_room=lambda snapshot: self._show_room(snapshot, identity.session_id),
        )
        self._lobby_view.grid(row=0, column=1, sticky="nsew")
        self._active_tab = "lobby"
        self._sidebar.set_active("lobby")
        self._connection_body.grid_remove()
        self._workspace_frame.grid(row=1, column=0, sticky="nsew", padx=28, pady=22)
        self._lobby_view.search_entry.focus_set()
        self._lobby_view.refresh()

    def _get_or_create_tab_view(self, tab_key: str) -> tk.Frame | None:
        if tab_key == "lobby":
            return self._lobby_view
        parent = self._workspace_frame
        controller = self._ranking_controller
        identity = self._identity
        if parent is None or controller is None or identity is None:
            return None
        if tab_key == "practice":
            if self._practice_view is None and self._practice_controller is not None:
                self._practice_view = PracticeView(
                    parent,
                    self._practice_controller,
                    role=identity.role,
                    font_family=self._family,
                    submit=self._submit,
                    on_login_screen=self._show_login_again,
                    on_leave=self._leave_auth,
                    on_active_changed=self._on_practice_active_changed,
                )
            return self._practice_view
        if tab_key == "online":
            return self._online_view
        if tab_key == "leaderboard":
            if self._leaderboard_view is None:
                self._leaderboard_view = LeaderboardView(
                    parent, controller, player_id=identity.player_id,
                    font_family=self._family, submit=self._submit,
                    on_login_screen=self._show_login_again, on_leave=self._leave_auth,
                )
            return self._leaderboard_view
        if identity.role is not Role.PLAYER:
            return None
        if tab_key == "profile":
            if self._profile_view is None:
                self._profile_view = ProfileView(
                    parent, controller, font_family=self._family, submit=self._submit,
                    on_login_screen=self._show_login_again, on_leave=self._leave_auth,
                    on_profile_updated=self._on_profile_updated,
                )
            return self._profile_view
        if tab_key == "history":
            if self._history_view is None:
                self._history_view = HistoryView(
                    parent, controller, font_family=self._family, submit=self._submit,
                    on_login_screen=self._show_login_again, on_leave=self._leave_auth,
                )
            return self._history_view
        if tab_key == "records":
            if self._records_view is None:
                self._records_view = RecordsView(
                    parent, controller, font_family=self._family, submit=self._submit,
                    on_login_screen=self._show_login_again, on_leave=self._leave_auth,
                )
            return self._records_view
        if tab_key == "performance":
            if self._performance_view is None:
                self._performance_view = PerformanceView(
                    parent, controller, font_family=self._family, submit=self._submit,
                    on_login_screen=self._show_login_again, on_leave=self._leave_auth,
                )
            return self._performance_view
        return None

    def _on_practice_active_changed(self, active: bool) -> None:
        if self._sidebar is not None:
            self._sidebar.set_navigation_locked(active)

    def _on_profile_updated(self, profile: PlayerProfile) -> None:
        if self._identity is not None:
            self._identity = replace(self._identity, display_name=profile.display_name)
        if self._sidebar is not None:
            self._sidebar.set_display_name(profile.display_name)
        if self._lobby_view is not None:
            self._lobby_view.set_display_name(profile.display_name)

    def _switch_workspace_tab(self, tab_key: str) -> None:
        if self._task is not None or self._closing_task is not None:
            return
        if self._practice_view is not None and self._practice_view.is_active:
            return
        if self._workspace_frame is None or self._sidebar is None:
            return
        target = self._get_or_create_tab_view(tab_key)
        if target is None:
            return
        for view in (
            self._lobby_view, self._practice_view, self._online_view,
            self._leaderboard_view, self._records_view, self._performance_view,
            self._history_view, self._profile_view,
        ):
            if view is not None and view is not target:
                view.grid_remove()
        target.grid(row=0, column=1, sticky="nsew")
        self._active_tab = tab_key
        self._sidebar.set_active(tab_key)
        self._sync_controls()
        if tab_key == "lobby" and self._lobby_view is not None:
            self._lobby_view.refresh()
        elif hasattr(target, "refresh"):
            target.refresh()

    def _sidebar_logout(self) -> None:
        if self._task is not None or self._closing_task is not None or self._auth_view is None:
            return
        self._set_status("Đang đăng xuất…")
        self._submit(
            self._auth_view.controller.logout,
            lambda _: self._show_login_again("Đã đăng xuất."),
            on_error=self._logout_failed,
        )

    def _logout_failed(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._disconnect(str(error), ERROR)
        elif isinstance(error, AuthError):
            if error.code == ErrorCode.UNAUTHENTICATED:
                self._show_login_again(str(error))
            else:
                self._set_status(str(error), ERROR)
        else:
            LOGGER.error("Sidebar logout failed: %s", type(error).__name__)
            self._set_status("Không hoàn tất được thao tác đăng xuất.", ERROR)

    def _sidebar_disconnect(self) -> None:
        if self._task is not None or self._closing_task is not None:
            return
        self._disconnect("Đã ngắt kết nối")

    def _close_lobby(self) -> None:
        if self._result_view is not None:
            self._result_view.destroy()
            self._result_view = None
        if self._race_view is not None:
            self._race_view.destroy()
            self._race_view = None
        if self._room_view is not None:
            self._room_view.destroy()
            self._room_view = None
        for attr in (
            "_admin_view", "_lobby_view", "_practice_view", "_online_view", "_leaderboard_view",
            "_records_view", "_performance_view", "_history_view", "_profile_view",
            "_sidebar", "_workspace_frame",
        ):
            widget = getattr(self, attr)
            if widget is not None:
                widget.destroy()
                setattr(self, attr, None)
        if self._chat_controller is not None:
            self._chat_controller.close()
            self._chat_controller = None
        self._lobby_controller = None
        self._ranking_controller = None
        self._practice_controller = None
        self._identity = None
        self._active_tab = "lobby"
        self._connection_body.grid()

    def _show_room(self, snapshot: RoomSnapshot, identity_id: str) -> None:
        if self._lobby_controller is not None:
            self._lobby_controller.clear_pending_events()
        if self._workspace_frame is not None:
            self._workspace_frame.grid_remove()
        self._room_view = RoomView(
            self.root, snapshot, identity_id=identity_id, font_family=self._family,
            on_leave=self._leave_room,
            on_ready=self._toggle_ready,
            on_difficulty=self._change_difficulty,
            on_chat=self._send_room_chat,
        )
        self._room_view.grid(row=1, column=0, sticky="nsew", padx=44, pady=22)

    def _send_room_chat(self, content: str) -> None:
        controller, view = self._chat_controller, self._room_view
        if controller is None or view is None or self._task is not None:
            return
        room_id = view.room_id

        def on_sent(_: None) -> None:
            self._drain_chat_events()

        def on_err(error: Exception) -> None:
            if isinstance(error, ConnectionError):
                self._disconnect(str(error), ERROR)
            elif isinstance(error, ChatError):
                view.message.set(str(error))

        self._submit(lambda: controller.send_room_chat(room_id, content), on_sent, on_error=on_err)

    def _leave_room(self) -> None:
        controller = self._lobby_controller
        view = self._result_view or self._race_view or self._room_view
        if controller is None or view is None or self._task is not None:
            return
        room_id = view.room_id
        view.message.set("")
        self._submit(lambda: controller.leave_room(room_id), self._return_to_lobby,
                     on_error=self._room_action_failed)

    def _send_progress(self, race_id: str, correct_chars: int) -> None:
        controller = self._lobby_controller
        if controller is None:
            return
        try:
            controller.send_progress(race_id, correct_chars)
        except ConnectionError as error:
            self._disconnect(str(error), ERROR)

    def _submit_finish(self, race_id: str, content: str) -> None:
        controller = self._lobby_controller
        if controller is None or self._race_view is None or self._task is not None:
            return

        def on_finish_ok(item: RaceResultItem) -> None:
            if self._race_view is not None and self._race_view.race_id == race_id:
                self._race_view.handle_finish_accepted(item)
                self._drain_room_events()

        def on_finish_err(error: Exception) -> None:
            if (
                isinstance(error, LobbyError)
                and error.code in (ErrorCode.INVALID_FINISH_LENGTH, ErrorCode.INVALID_DURATION)
                and self._race_view is not None
                and self._race_view.race_id == race_id
            ):
                self._race_view.handle_finish_rejected(str(error))
                return
            self._room_action_failed(error)

        self._submit(
            lambda: controller.submit_finish(race_id, content),
            on_finish_ok,
            on_error=on_finish_err,
        )

    def _replay_room(self) -> None:
        controller, view = self._lobby_controller, self._result_view
        if controller is None or view is None or self._task is not None:
            return
        room_id = view.room_id
        view.message.set("")

        def on_replayed(snapshot: RoomSnapshot) -> None:
            self._reopen_waiting_room(snapshot)

        self._submit(
            lambda: controller.replay(room_id),
            on_replayed,
            on_error=self._room_action_failed,
        )

    def _reopen_waiting_room(self, snapshot: RoomSnapshot) -> None:
        if self._result_view is not None:
            self._result_view.destroy()
            self._result_view = None
        if self._race_view is not None:
            self._race_view.destroy()
            self._race_view = None
        if self._room_view is not None:
            self._room_view.display(snapshot)
            self._room_view.message.set("")
            self._room_view.grid()

    def _toggle_ready(self, ready: bool) -> None:
        controller, view = self._lobby_controller, self._room_view
        if controller is None or view is None or self._task is not None:
            return
        room_id = view.room_id
        view.message.set("")

        def on_ready_confirmed(confirmed: bool) -> None:
            if self._room_view is not None and self._room_view.room_id == room_id:
                self._room_view.apply_ready(confirmed)
                self._drain_room_events()

        self._submit(
            lambda: controller.set_ready(room_id, ready),
            on_ready_confirmed,
            on_error=self._room_action_failed,
        )

    def _change_difficulty(self, difficulty: Difficulty) -> None:
        controller, view = self._lobby_controller, self._room_view
        if controller is None or view is None or self._task is not None:
            return
        room_id = view.room_id
        view.message.set("")

        def on_difficulty_changed(snapshot: RoomSnapshot) -> None:
            if self._room_view is not None and self._room_view.room_id == snapshot.room_id:
                self._room_view.display(snapshot)

        self._submit(
            lambda: controller.set_difficulty(room_id, difficulty),
            on_difficulty_changed,
            on_error=self._room_action_failed,
        )

    def _return_to_lobby(self, _: None = None) -> None:
        if self._result_view is not None:
            self._result_view.destroy()
            self._result_view = None
        if self._race_view is not None:
            self._race_view.destroy()
            self._race_view = None
        if self._room_view is not None:
            self._room_view.destroy()
            self._room_view = None
        if self._lobby_controller is not None:
            self._lobby_controller.clear_pending_events()
        if self._workspace_frame is not None:
            self._workspace_frame.grid()
        if self._lobby_view is not None:
            for view in (
                self._practice_view, self._online_view, self._leaderboard_view,
                self._records_view, self._performance_view, self._history_view, self._profile_view,
            ):
                if view is not None:
                    view.grid_remove()
            self._lobby_view.grid(row=0, column=1, sticky="nsew")
        self._active_tab = "lobby"
        if self._sidebar is not None:
            self._sidebar.set_active("lobby")
        self._sync_controls()
        if self._lobby_view is not None:
            self._lobby_view.refresh()

    def _drain_room_events(self) -> None:
        controller = self._lobby_controller
        active = self._result_view or self._race_view or self._room_view
        if controller is None or active is None:
            return
        snapshot = controller.poll_room(active.room_id)
        if snapshot is not None:
            if self._room_view is not None:
                self._room_view.display(snapshot)
            if self._result_view is not None:
                if snapshot.state is RoomState.WAITING:
                    self._reopen_waiting_room(snapshot)
                elif self._identity is not None:
                    self._result_view.set_host(snapshot.host_id == self._identity.session_id)
        for event in controller.poll_race_events():
            self._handle_race_event(event)

    def _handle_race_event(self, event: DecodedMessage) -> None:
        body = event.payload
        if event.command is ServerMessage.TEXT and self._room_view is not None:
            if self._result_view is not None:
                self._result_view.destroy()
                self._result_view = None
            if self._race_view is not None:
                self._race_view.destroy()
            self._room_view.grid_remove()
            self._race_view = RaceView(
                self.root,
                room_snapshot=self._room_view.snapshot,
                race_id=body["race_id"],
                text_content=body["content"],
                char_count=body["char_count"],
                identity_id=self._identity.session_id if self._identity is not None else "",
                font_family=self._family,
                on_leave=self._leave_room,
                on_progress=self._send_progress,
                on_finish=self._submit_finish,
            )
            self._race_view.grid(row=1, column=0, sticky="nsew", padx=44, pady=22)
        elif event.command is ServerMessage.COUNTDOWN and self._race_view is not None:
            if body.get("race_id") == self._race_view.race_id:
                self._race_view.set_countdown(body["seconds"])
        elif event.command is ServerMessage.GO and self._race_view is not None:
            if body.get("race_id") == self._race_view.race_id:
                self._race_view.set_go(body["time_limit"])
        elif event.command is ServerMessage.RACE and self._race_view is not None:
            if body.get("race_id") == self._race_view.race_id:
                self._race_view.update_progress(parse_race_progress(body))
        elif event.command is ServerMessage.RACE_CANCELLED:
            if self._race_view is not None and body.get("race_id") == self._race_view.race_id:
                self._race_view.destroy()
                self._race_view = None
            if self._room_view is not None:
                self._room_view.grid()
                self._room_view.message.set("Cuộc đua đã bị hủy vì không đủ người chơi.")
        elif event.command is ServerMessage.RESULT:
            result = parse_race_result(body)
            if self._race_view is not None and result.race_id == self._race_view.race_id:
                self._race_view.destroy()
                self._race_view = None
            if self._room_view is not None and self._identity is not None:
                snap = self._room_view.snapshot
                self._result_view = ResultView(
                    self.root,
                    room_id=snap.room_id,
                    room_name=snap.room_name,
                    result=result,
                    identity_id=self._identity.session_id,
                    role=self._identity.role,
                    is_host=snap.host_id == self._identity.session_id,
                    font_family=self._family,
                    on_replay=self._replay_room,
                    on_leave=self._leave_room,
                )
                self._result_view.grid(row=1, column=0, sticky="nsew", padx=44, pady=22)
        elif event.command is ServerMessage.SAVE_STATUS and self._result_view is not None:
            if body.get("race_id") == self._result_view.race_id:
                self._result_view.set_save_status(body["status"])

    def _room_action_failed(self, error: Exception) -> None:
        active = self._result_view or self._race_view or self._room_view
        if isinstance(error, ConnectionError):
            self._disconnect(str(error), ERROR)
        elif isinstance(error, LobbyError):
            if error.code == ErrorCode.UNAUTHENTICATED:
                self._show_login_again(str(error))
            elif error.code == ErrorCode.NOT_IN_ROOM:
                self._return_to_lobby()
            elif active is not None:
                if self._room_view is not None:
                    self._room_view.reset_difficulty_selection()
                active.message.set(str(error))
        elif active is not None:
            LOGGER.error("Room action failed: %s", type(error).__name__)
            if self._room_view is not None:
                self._room_view.reset_difficulty_selection()
            active.message.set("Không hoàn tất được thao tác trong phòng.")

    def _show_login_again(self, message: str) -> None:
        self._close_lobby()
        if self._result is not None:
            self._set_status(f"Đã kết nối  ·  {self._result.host}:{self._result.port}", SUCCESS)
        self._auth_view.show_login(message=message)

    def _leave_auth(self, message: str, failure: bool) -> None:
        self._disconnect(message, ERROR if failure else MUTED)

    def _disconnect(self, message: str, color: str = MUTED) -> None:
        self._result = None
        self._close_lobby()
        if self._auth_view is not None:
            self._auth_view.destroy()
            self._auth_view = None
            self._connection_form.pack(fill="both", expand=True, padx=24, pady=20)
        self._set_status("Đang ngắt kết nối…" if color == MUTED else message, color)
        self._submit(self.controller.disconnect, lambda _: self._set_status(message, color))

    def _handle_error(self, error: Exception) -> None:
        if isinstance(error, HandshakeError):
            message = "Máy chủ từ chối HELLO hoặc dùng phiên bản VTRP khác."
        elif isinstance(error, ValueError):
            message = "Nhập IPv4 hợp lệ và cổng TCP từ 1 đến 65535."
        elif isinstance(error, OSError):
            message = "Không kết nối được. Kiểm tra địa chỉ, cổng và trạng thái máy chủ."
        else:
            LOGGER.exception("Connection screen action failed")
            message = "Không hoàn tất được thao tác kết nối."
        self._set_status(message, ERROR)

    def _tick(self) -> None:
        if self._closing_task is not None:
            if self._closing_task.done():
                error = self._closing_task.exception()
                if error is not None:
                    LOGGER.error("Connection close failed: %s", type(error).__name__)
                self._executor.shutdown(wait=False)
                self.root.destroy()
                return
        elif self._task is not None and self._task.done():
            complete = self._on_complete
            self._task = self._on_complete = None
            complete()
            self._sync_controls()
        elif self._task is None and self._result is not None and not self.controller.is_connected:
            self._disconnect("Kết nối với máy chủ đã bị ngắt.", ERROR)
        elif self._task is None and self._practice_view is not None and self._practice_view.is_active:
            self._practice_view.poll_events()
        elif self._task is None and (
            self._result_view is not None or self._race_view is not None or self._room_view is not None
        ):
            try:
                self._drain_room_events()
            except ConnectionError as error:
                self._room_action_failed(error)
        if self._task is None and self._chat_controller is not None:
            self._drain_chat_events()
        self.root.after(75, self._tick)

    def _drain_chat_events(self) -> None:
        controller = self._chat_controller
        if controller is None:
            return
        try:
            events = controller.poll_events()
        except ConnectionError as error:
            self._disconnect(str(error), ERROR)
            return
        for event in events:
            if event.command is ServerMessage.ONLINE_UPDATE and self._online_view is not None:
                self._online_view.apply_online_users(parse_online_users(event.payload))
            elif event.command is ServerMessage.CHAT_MESSAGE and self._room_view is not None:
                msg = parse_room_chat(event.payload)
                if msg.room_id == self._room_view.room_id:
                    is_self = self._identity is not None and msg.sender_id == self._identity.session_id
                    self._room_view.append_chat(msg.sender_name, msg.content, msg.sent_at, is_self=is_self)
            elif event.command is ServerMessage.PRIVATE_MESSAGE and self._online_view is not None:
                msg = parse_private_chat(event.payload)
                self._online_view.receive_private_message(msg)
                if self._active_tab != "online" and self._result is not None:
                    self._set_status(
                        f"Tin nhắn riêng mới từ {msg.sender_name}: {msg.content[:40]}",
                        BLUE,
                    )

    def close(self) -> None:
        if self._closing_task is None:
            self._closing_task = self._executor.submit(self.controller.disconnect)
            self._set_status("Đang đóng kết nối…")
            self._sync_controls()
