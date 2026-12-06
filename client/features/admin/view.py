"""Admin Dashboard view managing texts, accounts, and system statistics."""

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import simpledialog, ttk

from client.features.admin.controller import (
    AdminController, AdminError, ManagedAccountPage, ManagedAccountSummary,
    ManagedTextDetail, ManagedTextPage, ManagedTextSummary, SystemStats,
)
from client.ui.theme import (
    configure_zebra_tags, get_palette, release_widget_refs, resolve_theme_color,
    theme_hook, theme_tree_tag, theme_widget,
)
from common.constants import (
    EASY_MAX_CHARS, EASY_MIN_CHARS, HARD_MAX_CHARS, HARD_MIN_CHARS,
    MEDIUM_MAX_CHARS, MEDIUM_MIN_CHARS,
)
from common.enums import Difficulty, Role
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)
_DIFF_BOUNDS = {
    Difficulty.EASY: (EASY_MIN_CHARS, EASY_MAX_CHARS),
    Difficulty.MEDIUM: (MEDIUM_MIN_CHARS, MEDIUM_MAX_CHARS),
    Difficulty.HARD: (HARD_MIN_CHARS, HARD_MAX_CHARS),
}


class TextEditorDialog(simpledialog.Dialog):
    """Modal dialog for creating or versioning a typing passage."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        title: str,
        initial: ManagedTextDetail | None = None,
    ) -> None:
        self._initial = initial
        super().__init__(parent, title=title)

    def body(self, master: tk.Frame) -> ttk.Entry:
        p = get_palette()
        self.configure(bg=p.SURFACE)
        master.configure(bg=p.SURFACE)

        self.title_var = tk.StringVar(master, value=self._initial.title if self._initial else "")
        self.diff_var = tk.StringVar(
            master, value=self._initial.difficulty.value if self._initial else "EASY",
        )
        self.count_var = tk.StringVar(master)
        self.error_var = tk.StringVar(master)

        ttk.Label(master, text="Tiêu đề").grid(row=0, column=0, sticky="w", padx=8, pady=4)
        title_entry = ttk.Entry(master, textvariable=self.title_var, width=48)
        title_entry.grid(row=0, column=1, sticky="ew", padx=8, pady=4)

        ttk.Label(master, text="Độ khó").grid(row=1, column=0, sticky="w", padx=8, pady=4)
        diff_box = ttk.Combobox(
            master, textvariable=self.diff_var, values=("EASY", "MEDIUM", "HARD"), state="readonly",
        )
        diff_box.grid(row=1, column=1, sticky="ew", padx=8, pady=4)

        ttk.Label(master, text="Nội dung").grid(row=2, column=0, sticky="nw", padx=8, pady=4)
        self.content_text = tk.Text(
            master, width=54, height=6, wrap="word",
            bg=p.SURFACE_ALT, fg=p.TEXT, insertbackground=p.TEXT,
            highlightbackground=p.BORDER, highlightcolor=p.BLUE, highlightthickness=1,
            relief="flat", bd=4, font=("Segoe UI", 10),
        )
        if self._initial:
            self.content_text.insert("1.0", self._initial.content)
        self.content_text.grid(row=2, column=1, sticky="nsew", padx=8, pady=4)
        self.content_text.bind("<KeyRelease>", self._update_count)
        diff_box.bind("<<ComboboxSelected>>", self._update_count)

        ttk.Label(master, textvariable=self.count_var, foreground=p.BLUE).grid(
            row=3, column=1, sticky="w", padx=8, pady=(0, 2),
        )
        ttk.Label(
            master,
            text="EASY: 50–100 · MEDIUM: 101–250 · HARD: 251–500 ký tự (1 dòng).",
            foreground=p.MUTED,
        ).grid(row=4, column=1, sticky="w", padx=8, pady=(0, 4))
        ttk.Label(master, textvariable=self.error_var, foreground=p.ERROR).grid(
            row=5, column=0, columnspan=2, sticky="w", padx=8, pady=4,
        )
        self._update_count()
        return title_entry

    def buttonbox(self) -> None:
        p = get_palette()
        box = tk.Frame(self, bg=p.SURFACE)
        ttk.Button(box, text="Lưu", style="Connect.TButton", command=self.ok).pack(side="left", padx=5, pady=6)
        ttk.Button(box, text="Hủy", style="Secondary.TButton", command=self.cancel).pack(side="left", padx=5, pady=6)
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)
        box.pack()

    def _update_count(self, _event: tk.Event | None = None) -> None:
        length = len(self.content_text.get("1.0", "end-1c").strip())
        diff = Difficulty(self.diff_var.get())
        low, high = _DIFF_BOUNDS[diff]
        self.count_var.set(f"Độ dài hiện tại: {length} ký tự (yêu cầu {diff.value}: {low}–{high})")

    def validate(self) -> bool:
        title = self.title_var.get().strip()
        content = self.content_text.get("1.0", "end-1c").strip()
        diff = Difficulty(self.diff_var.get())
        low, high = _DIFF_BOUNDS[diff]
        if not title or len(title) > 100:
            self.error_var.set("Tiêu đề từ 1 đến 100 ký tự.")
            return False
        if not content or "\n" in content or "\r" in content:
            self.error_var.set("Nội dung văn bản phải là 1 dòng không rỗng.")
            return False
        if not low <= len(content) <= high:
            self.error_var.set(f"Độ khó {diff.value} yêu cầu độ dài {low}–{high} ký tự (hiện có {len(content)}).")
            return False
        return True

    def apply(self) -> None:
        self.result = {
            "title": self.title_var.get().strip(),
            "difficulty": Difficulty(self.diff_var.get()),
            "content": self.content_text.get("1.0", "end-1c").strip(),
        }


class AdminView(tk.Frame):
    """Full-window Admin Portal with Texts, Accounts, and System Stats tabs."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: AdminController,
        *,
        display_name: str,
        font_family: str,
        submit: Callable,
        on_logout: Callable[[], None],
        on_disconnect: Callable[[], None],
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
    ) -> None:
        p = get_palette()
        super().__init__(parent, bg=p.BACKGROUND)
        theme_widget(self, bg="BACKGROUND")
        self._controller = controller
        self._family = font_family
        self._submit = submit
        self._on_logout = on_logout
        self._on_disconnect = on_disconnect
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False
        self._message_color = "MUTED"

        self._texts_by_id: dict[str, ManagedTextSummary] = {}
        self._accounts_by_id: dict[str, ManagedAccountSummary] = {}
        self._text_page: ManagedTextPage | None = None
        self._account_page: ManagedAccountPage | None = None

        self.message = tk.StringVar(self)
        self.text_page_label = tk.StringVar(self)
        self.account_page_label = tk.StringVar(self)
        self.stats_vars: dict[str, tk.StringVar] = {}

        self._build(display_name)
        theme_hook(self, "refresh_theme")
        self.set_busy(False)

    def _build(self, display_name: str) -> None:
        p = get_palette()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = theme_widget(tk.Frame(self, bg=p.BACKGROUND), bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        left = theme_widget(tk.Frame(header, bg=p.BACKGROUND), bg="BACKGROUND")
        left.pack(side="left", fill="x", expand=True)
        theme_widget(
            tk.Label(
                left, text="Cổng Quản trị (Admin)", bg=p.BACKGROUND, fg=p.TEXT,
                font=(self._family, 22, "bold"), anchor="w",
            ),
            bg="BACKGROUND", fg="TEXT",
        ).pack(fill="x")
        theme_widget(
            tk.Label(
                left, text=f"Quản trị viên: {display_name}", bg=p.BACKGROUND, fg=p.MUTED,
                font=(self._family, 10), anchor="w",
            ),
            bg="BACKGROUND", fg="MUTED",
        ).pack(fill="x")
        self.logout_button = ttk.Button(
            header, text="Đăng xuất", style="Secondary.TButton", command=self._on_logout,
        )
        self.logout_button.pack(side="right", padx=(8, 0))
        self.leave_button = ttk.Button(
            header, text="Đổi máy chủ", style="Secondary.TButton", command=self._on_disconnect,
        )
        self.leave_button.pack(side="right")

        self.notebook = ttk.Notebook(self)
        self.notebook.grid(row=1, column=0, sticky="nsew")
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        self._texts_tab = theme_widget(tk.Frame(self.notebook, bg=p.SURFACE), bg="SURFACE")
        self._accounts_tab = theme_widget(tk.Frame(self.notebook, bg=p.SURFACE), bg="SURFACE")
        self._stats_tab = theme_widget(tk.Frame(self.notebook, bg=p.SURFACE), bg="SURFACE")
        self.notebook.add(self._texts_tab, text="Văn bản thi đấu")
        self.notebook.add(self._accounts_tab, text="Tài khoản")
        self.notebook.add(self._stats_tab, text="Thống kê hệ thống")

        self._build_texts_tab()
        self._build_accounts_tab()
        self._build_stats_tab()

        self._feedback = theme_widget(
            tk.Label(
                self, textvariable=self.message, bg=p.BACKGROUND, fg=p.MUTED, font=(self._family, 10), anchor="w",
            ),
            bg="BACKGROUND",
        )
        self._feedback.grid(row=2, column=0, sticky="ew", pady=(8, 0))

    def _build_texts_tab(self) -> None:
        p = get_palette()
        body = theme_widget(tk.Frame(self._texts_tab, bg=p.SURFACE), bg="SURFACE")
        body.pack(fill="both", expand=True, padx=16, pady=14)

        bar = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        bar.pack(fill="x", pady=(0, 10))
        self.add_text_button = ttk.Button(
            bar, text="Thêm văn bản", style="Connect.TButton", command=self._add_text,
        )
        self.add_text_button.pack(side="left", padx=(0, 8))
        self.edit_text_button = ttk.Button(
            bar, text="Xem / Sửa", style="Secondary.TButton", command=self._edit_selected_text,
        )
        self.edit_text_button.pack(side="left", padx=(0, 8))
        self.toggle_text_button = ttk.Button(
            bar, text="Đổi trạng thái", style="Secondary.TButton", command=self._toggle_text_status,
        )
        self.toggle_text_button.pack(side="left")
        self.refresh_texts_button = ttk.Button(
            bar, text="Làm mới", style="Secondary.TButton", command=lambda: self.load_texts(1),
        )
        self.refresh_texts_button.pack(side="right")

        cols = (
            ("title", "Tiêu đề", 220, True),
            ("difficulty", "Độ khó", 85, False),
            ("version", "Phiên bản", 80, False),
            ("chars", "Số ký tự", 80, False),
            ("status", "Trạng thái", 100, False),
        )
        box = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        box.pack(fill="both", expand=True)
        self.text_table = ttk.Treeview(
            box, columns=[c[0] for c in cols], show="headings", style="Servers.Treeview", selectmode="browse",
        )
        for key, label, width, stretch in cols:
            self.text_table.heading(key, text=label, anchor="w")
            self.text_table.column(key, width=width, minwidth=width, stretch=stretch)
        configure_zebra_tags(self.text_table)
        theme_tree_tag(self.text_table, "active", foreground="SUCCESS")
        theme_tree_tag(self.text_table, "inactive", foreground="MUTED")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.text_table.yview)
        self.text_table.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text_table.pack(side="left", fill="both", expand=True)

        footer = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        footer.pack(fill="x", pady=(8, 0))
        theme_widget(
            tk.Label(footer, textvariable=self.text_page_label, bg=p.SURFACE, fg=p.MUTED, font=(self._family, 9)),
            bg="SURFACE", fg="MUTED",
        ).pack(side="left")
        self.text_next_btn = ttk.Button(
            footer, text="Trang sau", style="Secondary.TButton",
            command=lambda: self.load_texts(self._text_page.page + 1) if self._text_page else None,
        )
        self.text_next_btn.pack(side="right")
        self.text_prev_btn = ttk.Button(
            footer, text="Trang trước", style="Secondary.TButton",
            command=lambda: self.load_texts(self._text_page.page - 1) if self._text_page else None,
        )
        self.text_prev_btn.pack(side="right", padx=(8, 6))

    def _build_accounts_tab(self) -> None:
        p = get_palette()
        body = theme_widget(tk.Frame(self._accounts_tab, bg=p.SURFACE), bg="SURFACE")
        body.pack(fill="both", expand=True, padx=16, pady=14)

        bar = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        bar.pack(fill="x", pady=(0, 10))
        self.lock_acc_button = ttk.Button(
            bar, text="Khóa tài khoản", style="Danger.TButton",
            command=lambda: self._set_selected_account_status("LOCKED"),
        )
        self.lock_acc_button.pack(side="left", padx=(0, 8))
        self.unlock_acc_button = ttk.Button(
            bar, text="Mở khóa", style="Success.TButton",
            command=lambda: self._set_selected_account_status("ACTIVE"),
        )
        self.unlock_acc_button.pack(side="left")
        self.refresh_acc_button = ttk.Button(
            bar, text="Làm mới", style="Secondary.TButton", command=lambda: self.load_accounts(1),
        )
        self.refresh_acc_button.pack(side="right")

        cols = (
            ("id", "ID", 60, False),
            ("username", "Tên đăng nhập", 140, False),
            ("display_name", "Tên hiển thị", 180, True),
            ("role", "Vai trò", 90, False),
            ("status", "Trạng thái", 95, False),
        )
        box = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        box.pack(fill="both", expand=True)
        self.account_table = ttk.Treeview(
            box, columns=[c[0] for c in cols], show="headings", style="Servers.Treeview", selectmode="browse",
        )
        for key, label, width, stretch in cols:
            self.account_table.heading(key, text=label, anchor="w")
            self.account_table.column(key, width=width, minwidth=width, stretch=stretch)
        configure_zebra_tags(self.account_table)
        theme_tree_tag(self.account_table, "active", foreground="SUCCESS")
        theme_tree_tag(self.account_table, "locked", foreground="ERROR")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.account_table.yview)
        self.account_table.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.account_table.pack(side="left", fill="both", expand=True)

        footer = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        footer.pack(fill="x", pady=(8, 0))
        theme_widget(
            tk.Label(footer, textvariable=self.account_page_label, bg=p.SURFACE, fg=p.MUTED, font=(self._family, 9)),
            bg="SURFACE", fg="MUTED",
        ).pack(side="left")
        self.acc_next_btn = ttk.Button(
            footer, text="Trang sau", style="Secondary.TButton",
            command=lambda: self.load_accounts(self._account_page.page + 1) if self._account_page else None,
        )
        self.acc_next_btn.pack(side="right")
        self.acc_prev_btn = ttk.Button(
            footer, text="Trang trước", style="Secondary.TButton",
            command=lambda: self.load_accounts(self._account_page.page - 1) if self._account_page else None,
        )
        self.acc_prev_btn.pack(side="right", padx=(8, 6))

    def _build_stats_tab(self) -> None:
        p = get_palette()
        body = theme_widget(tk.Frame(self._stats_tab, bg=p.SURFACE), bg="SURFACE")
        body.pack(fill="both", expand=True, padx=16, pady=14)

        bar = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        bar.pack(fill="x", pady=(0, 12))
        theme_widget(
            tk.Label(bar, text="Tổng quan dữ liệu & kết nối thời gian thực", bg=p.SURFACE, fg=p.TEXT, font=(self._family, 12, "bold")),
            bg="SURFACE", fg="TEXT",
        ).pack(side="left")
        self.refresh_stats_button = ttk.Button(
            bar, text="Cập nhật thống kê", style="Connect.TButton", command=self.load_stats,
        )
        self.refresh_stats_button.pack(side="right")

        grid = theme_widget(tk.Frame(body, bg=p.SURFACE), bg="SURFACE")
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1, uniform="stat_cols")
        grid.columnconfigure(1, weight=1, uniform="stat_cols")

        biz_box = theme_widget(
            tk.Frame(grid, bg=p.SURFACE_ALT, highlightbackground=p.BORDER, highlightthickness=1),
            bg="SURFACE_ALT", highlightbackground="BORDER",
        )
        biz_box.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        theme_widget(tk.Frame(biz_box, bg=p.BLUE, height=3), bg="BLUE").pack(fill="x")
        biz_inner = theme_widget(tk.Frame(biz_box, bg=p.SURFACE_ALT), bg="SURFACE_ALT")
        biz_inner.pack(fill="both", expand=True, padx=16, pady=14)
        theme_widget(
            tk.Label(biz_inner, text="Dữ liệu hệ thống", bg=p.SURFACE_ALT, fg=p.BLUE, font=(self._family, 11, "bold"), anchor="w"),
            bg="SURFACE_ALT", fg="BLUE",
        ).pack(fill="x", pady=(0, 10))

        net_box = theme_widget(
            tk.Frame(grid, bg=p.SURFACE_ALT, highlightbackground=p.BORDER, highlightthickness=1),
            bg="SURFACE_ALT", highlightbackground="BORDER",
        )
        net_box.grid(row=0, column=1, sticky="nsew")
        theme_widget(tk.Frame(net_box, bg=p.PURPLE, height=3), bg="PURPLE").pack(fill="x")
        net_inner = theme_widget(tk.Frame(net_box, bg=p.SURFACE_ALT), bg="SURFACE_ALT")
        net_inner.pack(fill="both", expand=True, padx=16, pady=14)
        theme_widget(
            tk.Label(net_inner, text="Mạng & Phòng trực tuyến", bg=p.SURFACE_ALT, fg=p.PURPLE, font=(self._family, 11, "bold"), anchor="w"),
            bg="SURFACE_ALT", fg="PURPLE",
        ).pack(fill="x", pady=(0, 10))

        for parent_frame, accent_token, items in (
            (biz_inner, "BLUE", (
                ("total_accounts", "Tổng tài khoản"),
                ("active_players", "Player đang hoạt động"),
                ("locked_accounts", "Tài khoản bị khóa"),
                ("total_texts", "Tổng văn bản"),
                ("active_texts", "Văn bản đang kích hoạt"),
                ("total_races", "Tổng trận Multiplayer"),
                ("total_solo_practices", "Tổng lượt Luyện tập"),
            )),
            (net_inner, "PURPLE", (
                ("connected_clients", "Kết nối TCP đang mở"),
                ("authenticated_sessions", "Phiên đã xác thực"),
                ("active_rooms", "Phòng chờ / đấu đang mở"),
                ("active_races", "Cuộc đua đang diễn ra"),
                ("active_practices", "Phiên luyện tập đang chạy"),
            )),
        ):
            accent_color = getattr(p, accent_token)
            for key, label in items:
                var = tk.StringVar(self, value="—")
                self.stats_vars[key] = var
                row = theme_widget(
                    tk.Frame(parent_frame, bg=p.SURFACE, highlightbackground=p.BORDER, highlightthickness=1),
                    bg="SURFACE", highlightbackground="BORDER",
                )
                row.pack(fill="x", pady=3)
                inner_row = theme_widget(tk.Frame(row, bg=p.SURFACE), bg="SURFACE")
                inner_row.pack(fill="x", padx=12, pady=6)
                theme_widget(
                    tk.Label(inner_row, text=label, bg=p.SURFACE, fg=p.MUTED, font=(self._family, 10), anchor="w"),
                    bg="SURFACE", fg="MUTED",
                ).pack(side="left")
                theme_widget(
                    tk.Label(inner_row, textvariable=var, bg=p.SURFACE, fg=accent_color, font=(self._family, 11, "bold"), anchor="e"),
                    bg="SURFACE", fg=accent_token,
                ).pack(side="right")

    def refresh(self) -> None:
        self.load_texts(1)

    def _on_tab_changed(self, _event: tk.Event) -> None:
        if self._busy:
            return
        index = self.notebook.index(self.notebook.select())
        if index == 0:
            self.load_texts(self._text_page.page if self._text_page else 1)
        elif index == 1:
            self.load_accounts(self._account_page.page if self._account_page else 1)
        elif index == 2:
            self.load_stats()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for btn in (
            self.logout_button, self.leave_button, self.add_text_button, self.edit_text_button,
            self.toggle_text_button, self.refresh_texts_button, self.lock_acc_button,
            self.unlock_acc_button, self.refresh_acc_button, self.refresh_stats_button,
        ):
            btn.configure(state=state)
        tp = self._text_page
        self.text_prev_btn.configure(state="normal" if (not busy and tp and tp.page > 1) else "disabled")
        self.text_next_btn.configure(state="normal" if (not busy and tp and tp.page * tp.page_size < tp.total) else "disabled")
        ap = self._account_page
        self.acc_prev_btn.configure(state="normal" if (not busy and ap and ap.page > 1) else "disabled")
        self.acc_next_btn.configure(state="normal" if (not busy and ap and ap.page * ap.page_size < ap.total) else "disabled")

    def load_texts(self, page: int, *, force: bool = False) -> None:
        if self._busy and not force:
            return
        self._set_message("Đang tải danh sách văn bản…")
        controller = self._controller

        def on_loaded(result: ManagedTextPage) -> None:
            self._text_page = result
            self._texts_by_id = {item.text_id: item for item in result.entries}
            self.text_table.delete(*self.text_table.get_children())
            for idx, item in enumerate(result.entries):
                row_tag = "even" if idx % 2 else "odd"
                status_tag = "active" if item.status == "ACTIVE" else "inactive"
                self.text_table.insert(
                    "", "end", iid=item.text_id,
                    values=(item.title, item.difficulty.value, f"v{item.version}", item.char_count, item.status),
                    tags=(row_tag, status_tag),
                )
            self.text_page_label.set(f"Trang {result.page} · {result.total} văn bản")
            self._set_message("")
            self.set_busy(self._busy)

        self._submit(lambda: controller.list_texts(page=page), on_loaded, on_error=self._failure)

    def _add_text(self) -> None:
        if self._busy:
            return
        dialog = TextEditorDialog(self, title="Thêm văn bản mới")
        if dialog.result is None:
            return
        fields = dialog.result
        self._set_message("Đang thêm văn bản…")
        controller = self._controller

        def on_added(_: ManagedTextSummary) -> None:
            self._set_message("Đã thêm văn bản mới.", "SUCCESS")
            self.load_texts(1, force=True)

        self._submit(
            lambda: controller.add_text(
                title=fields["title"], content=fields["content"], difficulty=fields["difficulty"],
            ),
            on_added,
            on_error=self._failure,
        )

    def _edit_selected_text(self) -> None:
        if self._busy:
            return
        selection = self.text_table.selection()
        if not selection:
            self._set_message("Chọn một văn bản trong bảng để xem hoặc sửa.", "ERROR")
            return
        summary = self._texts_by_id[selection[0]]
        self._set_message("Đang tải nội dung văn bản…")
        controller = self._controller

        def on_detail(detail: ManagedTextDetail) -> None:
            self._set_message("")
            dialog = TextEditorDialog(self, title=f"Cập nhật văn bản (v{detail.version})", initial=detail)
            if dialog.result is None:
                return
            fields = dialog.result
            self._set_message("Đang lưu phiên bản mới…")
            self._submit(
                lambda: controller.update_text(
                    text_id=detail.text_id,
                    expected_version=detail.version,
                    title=fields["title"],
                    content=fields["content"],
                    difficulty=fields["difficulty"],
                ),
                lambda updated: (
                    self._set_message(f"Đã cập nhật lên v{updated.version}.", "SUCCESS"),
                    self.load_texts(self._text_page.page if self._text_page else 1, force=True),
                ),
                on_error=self._failure,
            )

        self._submit(
            lambda: controller.get_text(summary.text_id, summary.version),
            on_detail,
            on_error=self._failure,
        )

    def _toggle_text_status(self) -> None:
        if self._busy:
            return
        selection = self.text_table.selection()
        if not selection:
            self._set_message("Chọn một văn bản để đổi trạng thái.", "ERROR")
            return
        item = self._texts_by_id[selection[0]]
        new_status = "INACTIVE" if item.status == "ACTIVE" else "ACTIVE"
        controller = self._controller
        self._submit(
            lambda: controller.set_text_status(text_id=item.text_id, status=new_status),
            lambda updated: (
                self._set_message(f"Đã chuyển trạng thái sang {updated.status}.", "SUCCESS"),
                self.load_texts(self._text_page.page if self._text_page else 1, force=True),
            ),
            on_error=self._failure,
        )

    def load_accounts(self, page: int, *, force: bool = False) -> None:
        if self._busy and not force:
            return
        self._set_message("Đang tải danh sách tài khoản…")
        controller = self._controller

        def on_loaded(result: ManagedAccountPage) -> None:
            self._account_page = result
            self._accounts_by_id = {str(item.player_id): item for item in result.entries}
            self.account_table.delete(*self.account_table.get_children())
            for idx, item in enumerate(result.entries):
                row_tag = "even" if idx % 2 else "odd"
                status_tag = "active" if item.status == "ACTIVE" else "locked"
                self.account_table.insert(
                    "", "end", iid=str(item.player_id),
                    values=(item.player_id, item.username, item.display_name, item.role.value, item.status),
                    tags=(row_tag, status_tag),
                )
            self.account_page_label.set(f"Trang {result.page} · {result.total} tài khoản")
            self._set_message("")
            self.set_busy(self._busy)

        self._submit(lambda: controller.list_accounts(page=page), on_loaded, on_error=self._failure)

    def _set_selected_account_status(self, status: str) -> None:
        if self._busy:
            return
        selection = self.account_table.selection()
        if not selection:
            self._set_message("Chọn một tài khoản trong danh sách.", "ERROR")
            return
        item = self._accounts_by_id[selection[0]]
        if status == "LOCKED" and item.role is Role.ADMIN:
            self._set_message("Không thể khóa tài khoản Quản trị viên (ADMIN). Hãy chọn một tài khoản PLAYER.", "ERROR")
            return
        controller = self._controller
        self._submit(
            lambda: controller.set_account_status(player_id=item.player_id, status=status),
            lambda updated: (
                self._set_message(f"Tài khoản {updated.username}: {updated.status}.", "SUCCESS"),
                self.load_accounts(self._account_page.page if self._account_page else 1, force=True),
            ),
            on_error=self._failure,
        )

    def load_stats(self) -> None:
        if self._busy:
            return
        self._set_message("Đang cập nhật thống kê…")
        controller = self._controller

        def on_loaded(stats: SystemStats) -> None:
            for source in (stats.business or {}, stats.network or {}):
                for key, val in source.items():
                    if key in self.stats_vars:
                        self.stats_vars[key].set(str(val))
            self._set_message("Đã cập nhật thống kê hệ thống.", "SUCCESS")

        self._submit(lambda: controller.get_stats(section="ALL"), on_loaded, on_error=self._failure)

    def refresh_theme(self) -> None:
        """Re-apply semantic colors for the active theme palette."""
        self._feedback.configure(fg=resolve_theme_color(self._message_color))

    def _set_message(self, message: str, color: str = "MUTED") -> None:
        self._message_color = color
        self.message.set(message)
        self._feedback.configure(fg=resolve_theme_color(color))

    def _failure(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._on_leave(str(error), True)
        elif isinstance(error, AdminError) and error.code == ErrorCode.UNAUTHENTICATED:
            self._on_login_screen(str(error))
        elif isinstance(error, AdminError):
            self._set_message(str(error), "ERROR")
        else:
            LOGGER.error("Admin action failed: %s", type(error).__name__)
            self._set_message("Không hoàn tất được thao tác quản trị.", "ERROR")

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)
