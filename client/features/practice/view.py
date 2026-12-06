"""Solo Practice view supporting COUNTDOWN -> GO -> typing -> FINISH/CANCEL and history."""

import logging
import math
import time
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from tkinter import ttk

from client.features.practice.controller import (
    PracticeController, PracticeError, PracticeFinishResult, PracticeHistoryPage, PracticeStarted,
)
from client.features.race.typing_engine import TypingEngine, TypingSnapshot
from client.ui.theme import (
    ERROR, MUTED, SUCCESS, configure_zebra_tags, get_palette, release_widget_refs,
    resolve_theme_color, theme_hook, theme_text_tag, theme_widget,
)
from common.commands import ServerMessage
from common.enums import Difficulty, Role
from common.error_codes import ErrorCode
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
        self.rowconfigure(2, weight=1)
        if self._role is Role.PLAYER:
            self.rowconfigure(3, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        hdr_lbl = tk.Label(
            header, text="Luyện tập cá nhân",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(hdr_lbl, bg="BACKGROUND", fg="TEXT")
        hdr_lbl.pack(side="left", fill="x", expand=True)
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
        banner.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self._banner_accent = tk.Frame(banner, width=5)
        theme_widget(self._banner_accent, bg="BLUE")
        self._banner_accent.pack(side="left", fill="y")
        banner_body = tk.Frame(banner)
        theme_widget(banner_body, bg="SURFACE")
        banner_body.pack(side="left", fill="both", expand=True, padx=18, pady=10)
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
        arena.grid(row=2, column=0, sticky="nsew", pady=(0, 10))
        arena_body = tk.Frame(arena)
        theme_widget(arena_body, bg="SURFACE")
        arena_body.pack(fill="both", expand=True, padx=18, pady=12)

        self.passage_title = tk.StringVar(self, value="Đoạn văn luyện tập")
        p_lbl = tk.Label(
            arena_body, textvariable=self.passage_title,
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(p_lbl, bg="SURFACE", fg="TEXT")
        p_lbl.pack(fill="x", pady=(0, 4))
        self.target_text = tk.Text(
            arena_body, height=3, wrap="word",
            font=(self._family, 13), relief="flat", padx=14, pady=8,
            highlightthickness=1,
        )
        theme_widget(self.target_text, bg="SURFACE_ALT", fg="MUTED", highlightbackground="BORDER", highlightcolor="BORDER")
        theme_text_tag(self.target_text, "correct", foreground="SUCCESS", background="SUCCESS_BG")
        theme_text_tag(self.target_text, "wrong", foreground="ERROR", background="ERROR_BG")
        theme_text_tag(self.target_text, "pending", foreground="MUTED", background="SURFACE_ALT")
        self.target_text.configure(state="disabled")
        self.target_text.pack(fill="x", pady=(0, 8))

        self._hint_label = tk.Label(
            arena_body, textvariable=self.hint_var,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._hint_label, bg="SURFACE", fg="MUTED")
        self._hint_label.pack(fill="x", pady=(0, 4))

        action_row = tk.Frame(arena_body)
        theme_widget(action_row, bg="SURFACE")
        action_row.pack(side="bottom", fill="x", pady=(8, 0))
        self._feedback = tk.Label(
            action_row, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._feedback, bg="SURFACE", fg="MUTED")
        self._feedback.pack(side="left", fill="x", expand=True)
        self.finish_button = ttk.Button(
            action_row, text="Hoàn thành", style="Connect.TButton",
            command=self._submit_finish, state="disabled",
        )
        self.finish_button.pack(side="right")

        self.typing_input = tk.Text(
            arena_body, height=3, wrap="word",
            font=(self._family, 13), relief="flat", padx=12, pady=6,
            highlightthickness=1,
        )
        theme_widget(
            self.typing_input, bg="SURFACE", fg="TEXT", insertbackground="TEXT",
            highlightbackground="BORDER", highlightcolor="BLUE",
        )
        self.typing_input.configure(state="disabled")
        self.typing_input.pack(fill="both", expand=True)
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
            hist_body.pack(fill="both", expand=True, padx=18, pady=10)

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
                height=4,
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
            self.typing_input.configure(highlightbackground=p.BORDER, highlightcolor=p.BLUE, highlightthickness=1)
        self._hint_label.configure(fg=p.SUCCESS if self._can_finish else p.MUTED)
        self._feedback.configure(fg=resolve_theme_color(self._feedback_kind))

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

        self._submit(lambda: controller.start(difficulty), on_started, on_error=self._failure)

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
            self.passage_title.set(f"Đoạn văn luyện tập · {body['title']} ({body['char_count']} ký tự)")
            self.target_text.configure(state="normal")
            self.target_text.delete("1.0", "end")
            self.target_text.insert("1.0", body["content"])
            self.target_text.tag_remove("correct", "1.0", "end")
            self.target_text.tag_remove("wrong", "1.0", "end")
            self.target_text.tag_add("pending", "1.0", "end-1c")
            self.target_text.configure(state="disabled")
            self.metrics_var.set(f"Tạm tính: 0.0 WPM · 100.0% · 0/{self._typing.target_length}")
            self.hint_var.set("Đang đếm ngược. Ô nhập sẽ tự mở khi có hiệu lệnh GO.")
            self._hint_label.configure(fg=get_palette().MUTED)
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
                self.hint_var.set("Đã mở khóa nhập liệu. Gõ đủ ký tự và bấm Hoàn thành.")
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
        self._can_finish = snap.can_finish
        self.metrics_var.set(
            f"Tạm tính: {snap.temp_wpm:.1f} WPM · {snap.temp_accuracy:.1f}%"
            f" · {snap.typed_length}/{snap.target_length}"
        )
        p = get_palette()
        if snap.typed_length > snap.target_length:
            self.hint_var.set("Đã mở khóa nhập liệu. Gõ đủ ký tự và bấm Hoàn thành.")
            self._hint_label.configure(fg=p.MUTED)
            self._set_message(
                f"Đã nhập dư {snap.typed_length - snap.target_length} ký tự. Hãy xóa bớt trước khi Hoàn thành.",
                ERROR,
            )
        elif snap.can_finish:
            self.hint_var.set("Đã gõ đủ ký tự! Bấm nút Hoàn thành (hoặc Ctrl+Enter) để xem kết quả.")
            self._hint_label.configure(fg=p.SUCCESS)
            self._set_message("")
        else:
            self.hint_var.set("Đã mở khóa nhập liệu. Gõ đủ ký tự và bấm Hoàn thành.")
            self._hint_label.configure(fg=p.MUTED)
            self._set_message("")
        self._sync_controls()

    def _apply_target_tags(self, snap: TypingSnapshot) -> None:
        self.target_text.configure(state="normal")
        for tag in ("correct", "wrong", "pending"):
            self.target_text.tag_remove(tag, "1.0", "end")
        for index, status in enumerate(snap.statuses):
            self.target_text.tag_add(status, f"1.0 + {index} chars", f"1.0 + {index + 1} chars")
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
            note = (
                "Đã lưu vào lịch sử luyện tập."
                if result.saved
                else ("Chế độ Guest không lưu lịch sử." if self._role is Role.GUEST else "Chưa bật lưu trữ DB.")
            )
            self._end_session(
                status=f"Hoàn thành! {result.wpm:.2f} WPM · {result.accuracy:.2f}%",
                color=SUCCESS,
                hint=f"{result.correct_chars}/{result.total_chars} ký tự đúng · {result.duration_ms / 1000:.2f}s · {note}",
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
        self._go_monotonic = None
        self._deadline_monotonic = None
        self._banner_tone = "BLUE"
        self.timer_label.set("3s")
        self.status_banner.set("Đang chuẩn bị…")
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
        remaining = max(0, math.ceil(self._deadline_monotonic - time.monotonic()))
        self.timer_label.set(f"{remaining}s")
        if remaining > 0:
            self._timer_after_id = self.after(250, self._tick_timer)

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
