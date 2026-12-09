"""Solo Practice view supporting COUNTDOWN -> GO -> typing -> FINISH/CANCEL and history."""

import logging
import math
import time
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from tkinter import ttk

from client.features.practice.controller import (
    PracticeController, PracticeError, PracticeFinishResult, PracticeGhost, PracticeHistoryPage,
    PracticeStarted, parse_practice_ghost,
)
from client.features.race.race_canvas import RaceCanvas
from client.features.race.typing_engine import (
    TypingEngine, TypingSnapshot, describe_typing_feedback, format_char_mistakes,
    format_initial_metrics, format_typing_metrics, group_status_runs,
)
from client.ui.theme import (
    ERROR, MUTED, SUCCESS, configure_zebra_tags, get_palette, release_widget_refs,
    resolve_theme_color, theme_hook, theme_text_tag, theme_widget,
)
from common.commands import ServerMessage
from common.enums import Difficulty, ParticipantState, Role
from common.error_codes import ErrorCode
from common.models import RacePlayerProgress, RoomMember
from common.protocol import DecodedMessage


LOGGER = logging.getLogger(__name__)
_VIETNAM_TZ = timezone(timedelta(hours=7))
_DIFFICULTY_OPTIONS = {
    "Dễ (EASY)": Difficulty.EASY,
    "Vừa (MEDIUM)": Difficulty.MEDIUM,
    "Khó (HARD)": Difficulty.HARD,
}


def _format_local_time(iso_utc: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        return dt.astimezone(_VIETNAM_TZ).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return iso_utc


class PracticeView(tk.Frame):
    """Solo typing practice screen with optional PostgreSQL history for Player role."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: PracticeController,
        *,
        role: Role,
        font_family: str,
        submit: Callable,
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
        on_active_changed: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self._controller = controller
        self._role = role
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._on_active_changed = on_active_changed

        self._busy = False
        self._practice_id: str | None = None
        self._text_received = False
        self._started = False
        self._finished = False
        self._submitting_finish = False
        self._can_finish = False
        self._typing: TypingEngine | None = None
        self._go_monotonic: float | None = None
        self._deadline_monotonic: float | None = None
        self._timer_after_id: str | None = None
        self._eval_scheduled = False
        self._history_page: PracticeHistoryPage | None = None
        self._banner_tone = "BLUE"
        self._feedback_kind = "MUTED"
        self._active_ghost: PracticeGhost | None = None
        self._player_correct_chars = 0
        self._target_char_count = 0
        self._session_weak_keys: dict[str, int] = {}

        self.ghost_enabled_var = tk.BooleanVar(self, value=True)
        self.ghost_status_var = tk.StringVar(self, value="👻 Bóng ma: Bật (tự so tốc độ với kỷ lục tốt nhất)")
        self.weak_keys_var = tk.StringVar(self, value="Phím hay sai (phiên): Chưa ghi nhận lỗi.")
        self.difficulty_var = tk.StringVar(self, value="Dễ (EASY)")
        self.status_banner = tk.StringVar(self, value="Chọn độ khó và bấm Bắt đầu luyện tập")
        self.timer_label = tk.StringVar(self, value="—")
        self.metrics_var = tk.StringVar(self, value="Sẵn sàng luyện tập tự do.")
        self.hint_var = tk.StringVar(self, value="Đoạn văn sẽ hiện ra ngay sau khi bắt đầu.")
        self.message = tk.StringVar(self)
        self.history_page_label = tk.StringVar(self)

        self._build()
        self.set_busy(False)

    @property
    def is_active(self) -> bool:
        return self._practice_id is not None and not self._finished

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        if self._role is Role.PLAYER:
            self.rowconfigure(2, weight=4, minsize=345)
            self.rowconfigure(3, weight=1)
        else:
            self.rowconfigure(2, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        hdr_lbl = tk.Label(
            header, text="Luyện tập cá nhân",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(hdr_lbl, bg="BACKGROUND", fg="TEXT")
        hdr_lbl.pack(side="left", fill="x", expand=True)
        self.ghost_toggle = ttk.Checkbutton(
            header,
            text="Đua bóng ma",
            variable=self.ghost_enabled_var,
            command=self._on_ghost_toggled,
        )
        self.ghost_toggle.pack(side="left", padx=(0, 10))
        self.difficulty_picker = ttk.Combobox(
            header,
            textvariable=self.difficulty_var,
            values=tuple(_DIFFICULTY_OPTIONS),
            state="readonly",
            width=16,
        )
        self.difficulty_picker.pack(side="left", padx=(0, 8))
        self.start_button = ttk.Button(
            header, text="Bắt đầu luyện tập", style="Connect.TButton", command=self._start_practice,
        )
        self.start_button.pack(side="left", padx=(0, 8))
        self.cancel_button = ttk.Button(
            header, text="Hủy luyện tập", style="Secondary.TButton", command=self._cancel_practice,
        )
        self.cancel_button.pack(side="left")

        banner = tk.Frame(self, highlightthickness=1)
        theme_widget(banner, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        banner.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self._banner_accent = tk.Frame(banner, width=5)
        theme_widget(self._banner_accent, bg="BLUE")
        self._banner_accent.pack(side="left", fill="y")
        banner_body = tk.Frame(banner)
        theme_widget(banner_body, bg="SURFACE")
        banner_body.pack(side="left", fill="both", expand=True, padx=14, pady=6)
        left_info = tk.Frame(banner_body)
        theme_widget(left_info, bg="SURFACE")
        left_info.pack(side="left", fill="x", expand=True)
        self._banner_label = tk.Label(
            left_info, textvariable=self.status_banner,
            font=(self._family, 14, "bold"), anchor="w",
        )
        theme_widget(self._banner_label, bg="SURFACE", fg="BLUE")
        self._banner_label.pack(fill="x")
        metrics_lbl = tk.Label(
            left_info, textvariable=self.metrics_var,
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(metrics_lbl, bg="SURFACE", fg="MUTED")
        metrics_lbl.pack(fill="x", pady=(3, 0))
        self._timer_chip = tk.Frame(banner_body, highlightthickness=1)
        theme_widget(self._timer_chip, bg="BLUE_SOFT", highlightbackground="BLUE_LIGHT", highlightcolor="BLUE_LIGHT")
        self._timer_chip.pack(side="right", padx=(12, 0))
        self._timer_widget = tk.Label(
            self._timer_chip, textvariable=self.timer_label,
            font=(self._family, 18, "bold"), padx=14, pady=5, anchor="center",
        )
        theme_widget(self._timer_widget, bg="BLUE_SOFT", fg="BLUE")
        self._timer_widget.pack()

        arena = tk.Frame(self, highlightthickness=1)
        theme_widget(arena, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        arena.grid(row=2, column=0, sticky="nsew", pady=(0, 6))
        arena_body = tk.Frame(arena)
        theme_widget(arena_body, bg="SURFACE")
        arena_body.pack(fill="both", expand=True, padx=14, pady=8)

        passage_row = tk.Frame(arena_body)
        theme_widget(passage_row, bg="SURFACE")
        passage_row.pack(fill="x", pady=(0, 3))
        self.passage_title = tk.StringVar(self, value="Đoạn văn luyện tập")
        p_lbl = tk.Label(
            passage_row, textvariable=self.passage_title,
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(p_lbl, bg="SURFACE", fg="TEXT")
        p_lbl.pack(side="left", fill="x", expand=True)
        self._ghost_status_lbl = tk.Label(
            passage_row, textvariable=self.ghost_status_var,
            font=(self._family, 9, "bold"), anchor="e",
        )
        theme_widget(self._ghost_status_lbl, bg="SURFACE", fg="BLUE")
        self._ghost_status_lbl.pack(side="right", padx=(10, 0))

        self.ghost_canvas = RaceCanvas(
            arena_body,
            members=(
                RoomMember("you", "Bạn", False),
                RoomMember("ghost", "Bóng ma", False),
            ),
            identity_id="you",
            font_family=self._family,
            ghost_ids=("ghost",),
            compact=True,
        )
        self.ghost_canvas.pack(fill="x", pady=(0, 5))

        target_box = tk.Frame(arena_body)
        theme_widget(target_box, bg="SURFACE")
        target_box.pack(fill="x", pady=(0, 5))
        self.target_text = tk.Text(
            target_box,
            height=2 if self._role is Role.PLAYER else 3,
            wrap="word",
            font=(self._family, 12),
            relief="flat",
            padx=12,
            pady=5,
            highlightthickness=1,
        )
        theme_widget(self.target_text, bg="SURFACE_ALT", fg="MUTED", highlightbackground="BORDER", highlightcolor="BORDER")
        theme_text_tag(self.target_text, "correct", foreground="SUCCESS", background="SUCCESS_BG")
        theme_text_tag(self.target_text, "wrong", foreground="ERROR", background="ERROR_BG")
        theme_text_tag(self.target_text, "pending", foreground="MUTED", background="SURFACE_ALT")
        self.target_text.configure(state="disabled")
        target_scroll = ttk.Scrollbar(target_box, orient="vertical", command=self.target_text.yview)
        self.target_text.configure(yscrollcommand=target_scroll.set)
        target_scroll.pack(side="right", fill="y")
        self.target_text.pack(side="left", fill="x", expand=True)

        self._hint_label = tk.Label(
            arena_body, textvariable=self.hint_var,
            font=(self._family, 9), anchor="w",
        )
        theme_widget(self._hint_label, bg="SURFACE", fg="MUTED")
        self._hint_label.pack(fill="x", pady=(0, 3))

        action_row = tk.Frame(arena_body)
        theme_widget(action_row, bg="SURFACE")
        action_row.pack(side="bottom", fill="x", pady=(4, 0))
        info_col = tk.Frame(action_row)
        theme_widget(info_col, bg="SURFACE")
        info_col.pack(side="left", fill="x", expand=True)
        self._weak_keys_lbl = tk.Label(
            info_col, textvariable=self.weak_keys_var,
            font=(self._family, 9, "bold"), anchor="w",
        )
        theme_widget(self._weak_keys_lbl, bg="SURFACE", fg="MUTED")
        self._weak_keys_lbl.pack(fill="x")
        self._feedback = tk.Label(
            info_col, textvariable=self.message,
            font=(self._family, 9), anchor="w",
        )
        theme_widget(self._feedback, bg="SURFACE", fg="MUTED")
        self._feedback.pack(fill="x")
        self.finish_button = ttk.Button(
            action_row, text="Hoàn thành", style="Connect.TButton",
            command=self._submit_finish, state="disabled",
        )
        self.finish_button.pack(side="right", padx=(10, 0))

        typing_box = tk.Frame(arena_body)
        theme_widget(typing_box, bg="SURFACE")
        typing_box.pack(fill="both", expand=True)
        self.typing_input = tk.Text(
            typing_box, height=2 if self._role is Role.PLAYER else 3, wrap="word",
            font=(self._family, 12), relief="flat", padx=12, pady=6,
            highlightthickness=1,
        )
        theme_widget(
            self.typing_input, bg="SURFACE", fg="TEXT", insertbackground="TEXT",
            highlightbackground="BORDER_STRONG", highlightcolor="BLUE",
        )
        self.typing_input.configure(state="disabled")
        typing_scroll = ttk.Scrollbar(typing_box, orient="vertical", command=self.typing_input.yview)
        self.typing_input.configure(yscrollcommand=typing_scroll.set)
        typing_scroll.pack(side="right", fill="y")
        self.typing_input.pack(side="left", fill="both", expand=True)
        self.typing_input.bind("<KeyRelease>", self._schedule_evaluate)
        self.typing_input.bind("<<Modified>>", self._on_modified)
        self.typing_input.bind("<Control-Return>", lambda _event: (self._submit_finish(), "break")[1])
        for sequence in ("<<Paste>>", "<Control-v>", "<Control-V>", "<Shift-Insert>"):
            self.typing_input.bind(sequence, self._block_paste)

        if self._role is Role.PLAYER:
            hist_card = tk.Frame(self, highlightthickness=1)
            theme_widget(hist_card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
            hist_card.grid(row=3, column=0, sticky="nsew")
            hist_body = tk.Frame(hist_card)
            theme_widget(hist_body, bg="SURFACE")
            hist_body.pack(fill="both", expand=True, padx=14, pady=6)

            hist_hdr = tk.Frame(hist_body)
            theme_widget(hist_hdr, bg="SURFACE")
            hist_hdr.pack(fill="x", pady=(0, 6))
            h_lbl = tk.Label(
                hist_hdr, text="Lịch sử luyện tập cá nhân",
                font=(self._family, 11, "bold"), anchor="w",
            )
            theme_widget(h_lbl, bg="SURFACE", fg="TEXT")
            h_lbl.pack(side="left")
            self.refresh_history_button = ttk.Button(
                hist_hdr, text="Làm mới", style="Secondary.TButton", command=self.refresh,
            )
            self.refresh_history_button.pack(side="right")

            cols = (
                ("time", "Thời gian", 130, False),
                ("title", "Đoạn văn", 190, True),
                ("difficulty", "Độ khó", 75, False),
                ("wpm", "WPM", 75, False),
                ("accuracy", "Chính xác", 85, False),
                ("duration", "Thời gian gõ", 95, False),
            )
            table_box = tk.Frame(hist_body)
            theme_widget(table_box, bg="SURFACE")
            table_box.pack(fill="both", expand=True)
            self.history_table = ttk.Treeview(
                table_box,
                columns=[c[0] for c in cols],
                show="headings",
                style="Servers.Treeview",
                selectmode="none",
                height=2,
            )
            configure_zebra_tags(self.history_table)
            for key, label, width, stretch in cols:
                self.history_table.heading(key, text=label, anchor="w")
                self.history_table.column(key, width=width, minwidth=width, stretch=stretch)
            scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.history_table.yview)
            self.history_table.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side="right", fill="y")
            self.history_table.pack(side="left", fill="both", expand=True)

            hist_footer = tk.Frame(hist_body)
            theme_widget(hist_footer, bg="SURFACE")
            hist_footer.pack(fill="x", pady=(6, 0))
            self.next_button = ttk.Button(
                hist_footer, text="Trang sau", style="Secondary.TButton",
                command=lambda: self._load_history(self._history_page.page + 1) if self._history_page else None,
            )
            self.next_button.pack(side="right")
            self.previous_button = ttk.Button(
                hist_footer, text="Trang trước", style="Secondary.TButton",
                command=lambda: self._load_history(self._history_page.page - 1) if self._history_page else None,
            )
            self.previous_button.pack(side="right", padx=(8, 6))
            pg_lbl = tk.Label(
                hist_footer, textvariable=self.history_page_label,
                font=(self._family, 9),
            )
            theme_widget(pg_lbl, bg="SURFACE", fg="MUTED")
            pg_lbl.pack(side="left")
        theme_hook(self, "refresh_theme")

    def refresh_theme(self) -> None:
        p = get_palette()
        if self._banner_tone == "SUCCESS":
            self._banner_label.configure(fg=p.SUCCESS)
            self._banner_accent.configure(bg=p.SUCCESS)
            self._timer_chip.configure(bg=p.SUCCESS_BG, highlightbackground=p.SUCCESS_BORDER)
            self._timer_widget.configure(fg=p.SUCCESS, bg=p.SUCCESS_BG)
        elif self._banner_tone == "ERROR":
            self._banner_label.configure(fg=p.ERROR)
            self._banner_accent.configure(bg=p.ERROR)
            self._timer_chip.configure(bg=p.ERROR_BG, highlightbackground=p.ERROR_BORDER)
            self._timer_widget.configure(fg=p.ERROR, bg=p.ERROR_BG)
        else:
            self._banner_label.configure(fg=p.BLUE)
            self._banner_accent.configure(bg=p.BLUE)
            self._timer_chip.configure(bg=p.BLUE_SOFT, highlightbackground=p.BLUE_LIGHT)
            self._timer_widget.configure(fg=p.BLUE, bg=p.BLUE_SOFT)
        if self.is_active and self._started:
            self.typing_input.configure(highlightbackground=p.BLUE, highlightcolor=p.BLUE, highlightthickness=2)
        else:
            self.typing_input.configure(highlightbackground=p.BORDER_STRONG, highlightcolor=p.BLUE, highlightthickness=1)
        self._hint_label.configure(fg=p.SUCCESS if self._can_finish else p.MUTED)
        self._feedback.configure(fg=resolve_theme_color(self._feedback_kind))
        self._ghost_status_lbl.configure(
            fg=p.BLUE if (self._active_ghost is not None or self.ghost_enabled_var.get()) else p.MUTED,
        )
        self._weak_keys_lbl.configure(fg=p.ERROR if self._session_weak_keys else p.MUTED)

    def _on_ghost_toggled(self) -> None:
        if not self.is_active:
            self.ghost_status_var.set(
                "👻 Bóng ma: Bật (tự so tốc độ với kỷ lục tốt nhất)"
                if self.ghost_enabled_var.get()
                else "Bóng ma: Đang tắt"
            )
            self._update_ghost_canvas(elapsed_seconds=0.0)
            self.refresh_theme()

    def _update_ghost_canvas(
        self,
        *,
        elapsed_seconds: float | None = None,
        completed: bool = False,
    ) -> None:
        if completed:
            player_progress = 100.0
            player_status = ParticipantState.COMPLETED
        else:
            player_progress = (
                (100.0 * self._player_correct_chars) / self._target_char_count
                if self._target_char_count > 0 else 0.0
            )
            player_status = (
                ParticipantState.RACING if self._started else ParticipantState.PENDING_START
            )

        if not self.ghost_enabled_var.get():
            ghost_label = "Bóng ma (tắt)"
            ghost_progress = 0.0
            ghost_status = ParticipantState.PENDING_START
        elif self._active_ghost is None:
            ghost_label = "Bóng ma (chưa có PB)"
            ghost_progress = 0.0
            ghost_status = ParticipantState.PENDING_START
        else:
            ghost_label = f"Bóng ma ({self._active_ghost.wpm:.0f} WPM)"
            if elapsed_seconds is None:
                elapsed_seconds = (
                    max(0.0, time.monotonic() - self._go_monotonic)
                    if self._go_monotonic is not None else 0.0
                )
            duration_s = max(0.001, self._active_ghost.duration_ms / 1000.0)
            ratio = min(1.0, max(0.0, elapsed_seconds / duration_s))
            ghost_progress = round(ratio * 100.0, 1)
            ghost_status = (
                ParticipantState.COMPLETED
                if ratio >= 1.0
                else (ParticipantState.RACING if self._started else ParticipantState.PENDING_START)
            )

        self.ghost_canvas.update_players([
            RacePlayerProgress("you", "Bạn", self._player_correct_chars, round(player_progress, 1), player_status),
            RacePlayerProgress("ghost", ghost_label, 0, ghost_progress, ghost_status),
        ])

    def refresh(self) -> None:
        if self._role is Role.PLAYER and not self.is_active:
            self._load_history(1)

    def _load_history(self, page: int, *, force: bool = False) -> None:
        if (self._busy and not force) or self._role is not Role.PLAYER:
            return
        controller = self._controller

        def display(result: PracticeHistoryPage) -> None:
            self._history_page = result
            self.history_table.delete(*self.history_table.get_children())
            for idx, entry in enumerate(result.entries):
                row_tag = "even" if idx % 2 else "odd"
                self.history_table.insert(
                    "", "end",
                    values=(
                        _format_local_time(entry.finished_at),
                        entry.title,
                        entry.difficulty.value,
                        f"{entry.wpm:.2f}",
                        f"{entry.accuracy:.1f}%",
                        f"{entry.duration_ms / 1000:.2f}s",
                    ),
                    tags=(row_tag,),
                )
            self.history_page_label.set(f"Trang {result.page} · {result.total} lượt")
            self._sync_controls()

        self._submit(lambda: controller.get_history(page=page), display, on_error=self._failure)

    def _start_practice(self) -> None:
        if self._busy or self.is_active:
            return
        difficulty = _DIFFICULTY_OPTIONS[self.difficulty_var.get()]
        with_ghost = bool(self.ghost_enabled_var.get())
        self._set_message("Đang khởi tạo phiên luyện tập…")
        controller = self._controller

        def on_started(started: PracticeStarted) -> None:
            self._reset_arena()
            self._practice_id = started.practice_id
            self._finished = False
            self._set_message("")
            if self._on_active_changed is not None:
                self._on_active_changed(True)
            self._sync_controls()
            self.poll_events()

        self._submit(
            lambda: controller.start(difficulty, with_ghost=with_ghost),
            on_started,
            on_error=self._failure,
        )

    def _cancel_practice(self) -> None:
        if self._busy or not self.is_active or self._practice_id is None:
            return
        practice_id = self._practice_id
        self._set_message("Đang hủy phiên luyện tập…")
        controller = self._controller

        def on_cancelled(_: None) -> None:
            self._end_session(status="Đã hủy luyện tập", color=MUTED, hint="Chọn độ khó để luyện tập lượt mới.")
            self._set_message("Đã hủy lượt luyện tập.", MUTED)

        self._submit(lambda: controller.cancel(practice_id), on_cancelled, on_error=self._failure)

    def poll_events(self) -> None:
        if self._practice_id is None:
            return
        try:
            events = self._controller.poll_events()
        except ConnectionError as error:
            self._on_leave(str(error), True)
            return
        for event in events:
            self.handle_event(event)

    def handle_event(self, event: DecodedMessage) -> None:
        body = event.payload
        if body.get("practice_id") != self._practice_id:
            return
        if event.command is ServerMessage.PRACTICE_TEXT:
            self._typing = TypingEngine(body["content"])
            self._text_received = True
            self._player_correct_chars = 0
            self._target_char_count = int(body.get("char_count", self._typing.target_length))
            ghost = parse_practice_ghost(body.get("ghost")) if self.ghost_enabled_var.get() else None
            self._active_ghost = ghost
            if ghost is not None:
                self.ghost_status_var.set(
                    f"👻 Bóng ma: {ghost.wpm:.1f} WPM · {ghost.duration_ms / 1000:.2f}s"
                )
            elif self.ghost_enabled_var.get():
                self.ghost_status_var.set("👻 Chưa có bóng ma cho bài này — hoàn thành để tạo PB")
            else:
                self.ghost_status_var.set("Bóng ma: Đang tắt")
            self.passage_title.set(f"Đoạn văn luyện tập · {body['title']} ({body['char_count']} ký tự)")
            self.target_text.configure(state="normal")
            self.target_text.delete("1.0", "end")
            self.target_text.insert("1.0", body["content"])
            self.target_text.tag_remove("correct", "1.0", "end")
            self.target_text.tag_remove("wrong", "1.0", "end")
            self.target_text.tag_add("pending", "1.0", "end-1c")
            self.target_text.configure(state="disabled")
            self.metrics_var.set(
                format_initial_metrics(self._typing.target_words, self._typing.target_length),
            )
            self.hint_var.set("Đang đếm ngược. Ô nhập sẽ tự mở khi có hiệu lệnh GO.")
            self._hint_label.configure(fg=get_palette().MUTED)
            self._update_ghost_canvas(elapsed_seconds=0.0)
            self.refresh_theme()
        elif event.command is ServerMessage.PRACTICE_COUNTDOWN:
            if not self._started and not self._finished:
                seconds = int(body["seconds"])
                self._banner_tone = "BLUE"
                self.status_banner.set(f"Chuẩn bị luyện tập: {seconds}")
                self.timer_label.set(f"{seconds}s")
                self.refresh_theme()
        elif event.command is ServerMessage.PRACTICE_GO:
            if not self._finished:
                self._started = True
                self._banner_tone = "SUCCESS"
                now = time.monotonic()
                self._go_monotonic = now
                self._deadline_monotonic = now + max(0, int(body["time_limit"]))
                self.status_banner.set("GO! Bắt đầu gõ")
                self.hint_var.set("Đã mở khóa nhập liệu. Gõ tới từ cuối cùng và bấm Hoàn thành.")
                self.refresh_theme()
                self._sync_controls()
                self.typing_input.focus_set()
                self._tick_timer()
        elif event.command is ServerMessage.PRACTICE_TIMEOUT:
            self._end_session(
                status="Hết giờ luyện tập",
                color=ERROR,
                hint="Đã hết thời gian làm bài. Bạn có thể bắt đầu lượt mới.",
            )
            self._set_message("Hết thời gian luyện tập (TIMEOUT).", ERROR)

    def _block_paste(self, _event: tk.Event) -> str:
        self._set_message("Không được phép dán văn bản khi đang luyện tập.", ERROR)
        return "break"

    def _on_modified(self, _event: tk.Event) -> None:
        if self.typing_input.edit_modified():
            self.typing_input.edit_modified(False)
            self._schedule_evaluate()

    def _schedule_evaluate(self, _event: tk.Event | None = None) -> None:
        if self._eval_scheduled or not self._started or self._finished or self._typing is None:
            return
        self._eval_scheduled = True
        self.after_idle(self._evaluate_input)

    def _evaluate_input(self) -> None:
        self._eval_scheduled = False
        if not self._started or self._finished or self._typing is None:
            return
        raw_typed = self.typing_input.get("1.0", "end-1c")
        elapsed = (
            max(0.0, time.monotonic() - self._go_monotonic)
            if self._go_monotonic is not None else 0.0
        )
        snap = self._typing.evaluate(raw_typed, elapsed_seconds=elapsed)
        self._apply_target_tags(snap)
        self._player_correct_chars = snap.correct_chars
        self._can_finish = snap.can_finish
        self.metrics_var.set(format_typing_metrics(snap))
        self._update_ghost_canvas(elapsed_seconds=elapsed)
        p = get_palette()
        hint_text, is_ready, warning = describe_typing_feedback(
            snap,
            ready_hint="Đã sẵn sàng nộp bài! Bấm nút Hoàn thành (hoặc Ctrl+Enter) để xem kết quả.",
        )
        self.hint_var.set(hint_text)
        self._hint_label.configure(fg=p.SUCCESS if is_ready else p.MUTED)
        if warning:
            self._set_message(warning, ERROR)
        else:
            self._set_message("")
        self._sync_controls()

    def _apply_target_tags(self, snap: TypingSnapshot) -> None:
        self.target_text.configure(state="normal")
        for tag in ("correct", "wrong", "pending"):
            self.target_text.tag_remove(tag, "1.0", "end")
        for status, start, end in group_status_runs(snap.statuses):
            self.target_text.tag_add(status, f"1.0 + {start} chars", f"1.0 + {end} chars")
        self.target_text.configure(state="disabled")

    def _submit_finish(self) -> None:
        if (
            not self._started
            or self._finished
            or self._submitting_finish
            or self._busy
            or not self._can_finish
            or self._practice_id is None
            or self._typing is None
        ):
            return
        practice_id = self._practice_id
        content = self._typing.evaluate(
            self.typing_input.get("1.0", "end-1c"),
            elapsed_seconds=1.0,
        ).normalized_typed
        self._submitting_finish = True
        self._sync_controls()
        self._set_message("Đang chấm điểm…")
        controller = self._controller

        def on_finished(result: PracticeFinishResult) -> None:
            self._submitting_finish = False
            self._player_correct_chars = result.correct_chars
            self._target_char_count = result.total_chars
            ghost_note = ""
            if self._active_ghost is not None:
                delta_s = (result.duration_ms - self._active_ghost.duration_ms) / 1000.0
                if delta_s < 0:
                    ghost_note = f" · 🏆 Vượt bóng ma {abs(delta_s):.2f}s"
                elif delta_s == 0:
                    ghost_note = " · 🤝 Hòa bóng ma"
                else:
                    ghost_note = f" · 👻 Sau bóng ma +{delta_s:.2f}s"
            self._update_ghost_canvas(
                elapsed_seconds=result.duration_ms / 1000.0,
                completed=True,
            )
            for char, count in result.mistakes:
                self._session_weak_keys[char] = self._session_weak_keys.get(char, 0) + count
            if result.mistakes or self._session_weak_keys:
                run_text = (
                    "Sai lượt này: 0"
                    if not result.mistakes
                    else f"Sai lượt này: {format_char_mistakes(result.mistakes, limit=5)}"
                )
                session_sorted = sorted(
                    self._session_weak_keys.items(),
                    key=lambda item: (-item[1], item[0]),
                )
                self.weak_keys_var.set(
                    f"{run_text}  ·  Hay sai nhất (phiên): {format_char_mistakes(session_sorted, limit=6)}",
                )
            else:
                self.weak_keys_var.set("Lượt này gõ chuẩn 100% — chưa ghi nhận phím sai trong phiên!")
            note = (
                "Đã lưu vào lịch sử luyện tập."
                if result.saved
                else ("Chế độ Guest không lưu lịch sử." if self._role is Role.GUEST else "Chưa bật lưu trữ DB.")
            )
            self._end_session(
                status=f"Hoàn thành! {result.wpm:.2f} WPM · {result.accuracy:.2f}%",
                color=SUCCESS,
                hint=(
                    f"{result.correct_chars}/{result.total_chars} ký tự đúng · "
                    f"{result.duration_ms / 1000:.2f}s{ghost_note} · {note}"
                ),
            )
            self._set_message("Hoàn thành lượt luyện tập!", SUCCESS)
            if self._role is Role.PLAYER and result.saved:
                self._load_history(1, force=True)

        def on_error(error: Exception) -> None:
            self._submitting_finish = False
            if isinstance(error, PracticeError) and error.code in (
                ErrorCode.PRACTICE_TIMEOUT, ErrorCode.PRACTICE_ALREADY_FINISHED, ErrorCode.PRACTICE_NOT_FOUND,
            ):
                self._end_session(status="Phiên luyện tập đã kết thúc", color=ERROR, hint=str(error))
            self._failure(error)
            self._sync_controls()

        self._submit(lambda: controller.finish(practice_id, content), on_finished, on_error=on_error)

    def _reset_arena(self) -> None:
        self._cancel_timer()
        self._practice_id = None
        self._text_received = False
        self._started = False
        self._finished = False
        self._submitting_finish = False
        self._can_finish = False
        self._typing = None
        self._active_ghost = None
        self._player_correct_chars = 0
        self._target_char_count = 0
        self._go_monotonic = None
        self._deadline_monotonic = None
        self._banner_tone = "BLUE"
        self.timer_label.set("3s")
        self.status_banner.set("Đang chuẩn bị…")
        self.ghost_status_var.set(
            "👻 Bóng ma: Bật (đang chuẩn bị)" if self.ghost_enabled_var.get() else "Bóng ma: Đang tắt"
        )
        self._update_ghost_canvas(elapsed_seconds=0.0)
        self.refresh_theme()
        self.typing_input.configure(state="normal")
        self.typing_input.delete("1.0", "end")
        self.typing_input.configure(state="disabled")

    def _end_session(self, *, status: str, color: str, hint: str) -> None:
        self._cancel_timer()
        self._finished = True
        self._started = False
        self._submitting_finish = False
        self._can_finish = False
        self._practice_id = None
        self._controller.clear_events()
        self.status_banner.set(status)
        self._banner_tone = "SUCCESS" if color == SUCCESS else ("ERROR" if color == ERROR else "BLUE")
        self.timer_label.set("—")
        self.hint_var.set(hint)
        self.refresh_theme()
        self._banner_label.configure(fg=resolve_theme_color(color))
        if self._on_active_changed is not None:
            self._on_active_changed(False)
        self._sync_controls()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_controls()

    def _sync_controls(self) -> None:
        active = self.is_active
        can_type = active and self._started and not self._submitting_finish
        self.ghost_toggle.configure(state="disabled" if (self._busy or active) else "normal")
        self.difficulty_picker.configure(state="disabled" if (self._busy or active) else "readonly")
        self.start_button.configure(state="disabled" if (self._busy or active) else "normal")
        self.cancel_button.configure(state="normal" if (active and not self._busy and not self._submitting_finish) else "disabled")
        self.typing_input.configure(state="normal" if can_type else "disabled")
        can_finish = can_type and self._can_finish and not self._busy
        self.finish_button.configure(
            state="normal" if can_finish else "disabled",
            style="Success.TButton" if can_finish else "Connect.TButton",
        )
        if self._role is Role.PLAYER:
            self.refresh_history_button.configure(state="disabled" if (self._busy or active) else "normal")
            page = self._history_page
            can_back = not self._busy and not active and page is not None and page.page > 1
            can_fwd = not self._busy and not active and page is not None and page.page * page.page_size < page.total
            self.previous_button.configure(state="normal" if can_back else "disabled")
            self.next_button.configure(state="normal" if can_fwd else "disabled")

    def destroy(self) -> None:
        self._cancel_timer()
        super().destroy()
        release_widget_refs(self)

    def _cancel_timer(self) -> None:
        if self._timer_after_id is not None:
            self.after_cancel(self._timer_after_id)
            self._timer_after_id = None

    def _tick_timer(self) -> None:
        self._timer_after_id = None
        if not self._started or self._finished or self._deadline_monotonic is None:
            return
        now = time.monotonic()
        remaining = max(0, math.ceil(self._deadline_monotonic - now))
        self.timer_label.set(f"{remaining}s")
        if self._go_monotonic is not None and self._active_ghost is not None:
            self._update_ghost_canvas(elapsed_seconds=max(0.0, now - self._go_monotonic))
        if remaining > 0:
            self._timer_after_id = self.after(200, self._tick_timer)

    def _set_message(self, message: str, color: str = MUTED) -> None:
        self.message.set(message)
        self._feedback_kind = color
        self._feedback.configure(fg=resolve_theme_color(color))

    def _failure(self, error: Exception) -> None:
        if isinstance(error, ConnectionError):
            self._on_leave(str(error), True)
        elif isinstance(error, PracticeError) and error.code == ErrorCode.UNAUTHENTICATED:
            self._on_login_screen(str(error))
        elif isinstance(error, PracticeError):
            self._set_message(str(error), ERROR)
        else:
            LOGGER.error("Practice action failed: %s", type(error).__name__)
            self._set_message("Không hoàn tất được thao tác luyện tập.", ERROR)
