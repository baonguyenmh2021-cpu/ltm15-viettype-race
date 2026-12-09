"""Tkinter multiplayer race screen: Canvas, NFC color-tagged text, and manual FINISH."""

import math
import time
import tkinter as tk
from collections.abc import Callable, Sequence
from tkinter import ttk

from client.features.race.race_canvas import RaceCanvas
from client.features.race.typing_engine import (
    TypingEngine, TypingSnapshot, describe_typing_feedback, format_initial_metrics,
    format_typing_metrics, group_status_runs,
)
from client.network.progress_limiter import ProgressLimiter
from client.ui.theme import (
    get_palette, release_widget_refs, theme_hook, theme_text_tag, theme_widget,
)
from common.enums import Difficulty
from common.models import RacePlayerProgress, RaceResultItem, RoomSnapshot


_DIFFICULTIES = {Difficulty.EASY: "Dễ", Difficulty.MEDIUM: "Vừa", Difficulty.HARD: "Khó"}


class RaceView(tk.Frame):
    """Multiplayer race view with Canvas lanes, NFC typing evaluation, and manual FINISH."""

    def __init__(
        self,
        parent: tk.Tk,
        *,
        room_snapshot: RoomSnapshot,
        race_id: str,
        text_content: str,
        char_count: int,
        identity_id: str = "",
        font_family: str = "TkDefaultFont",
        on_leave: Callable[[], None],
        on_progress: Callable[[str, int], None] | None = None,
        on_finish: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self.room_id = room_snapshot.room_id
        self.race_id = race_id
        self._char_count = char_count
        self._identity_id = identity_id
        self._family = font_family
        self._on_leave = on_leave
        self._on_progress = on_progress
        self._on_finish = on_finish

        self._typing = TypingEngine(text_content)
        self._limiter = ProgressLimiter()
        self._busy = False
        self._started = False
        self._completed = False
        self._finished = False
        self._submitting_finish = False
        self._can_finish = False
        self._go_monotonic: float | None = None
        self._deadline_monotonic: float | None = None
        self._timer_after_id: str | None = None
        self._flush_after_id: str | None = None
        self._eval_scheduled = False

        self.status_banner = tk.StringVar(self, value="Chuẩn bị xuất phát")
        self.timer_label = tk.StringVar(self, value="3s")
        self.metrics_var = tk.StringVar(
            self,
            value=format_initial_metrics(self._typing.target_words, self._typing.target_length),
        )
        self.hint_var = tk.StringVar(
            self, value="Đang đếm ngược. Ô nhập sẽ tự mở khi có hiệu lệnh GO.",
        )
        self.message = tk.StringVar(self)

        self._build(room_snapshot, text_content)

    def _build(self, room_snapshot: RoomSnapshot, text_content: str) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1, minsize=212)
        self._state_tone = "BLUE"

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        heading = tk.Frame(header)
        theme_widget(heading, bg="BACKGROUND")
        heading.pack(side="left", fill="x", expand=True)
        title_lbl = tk.Label(
            heading, text=room_snapshot.room_name,
            font=(self._family, 18, "bold"), anchor="w",
        )
        theme_widget(title_lbl, bg="BACKGROUND", fg="TEXT")
        title_lbl.pack(fill="x")
        sub_lbl = tk.Label(
            heading,
            text=(
                f"{len(room_snapshot.members)} người chơi · "
                f"{_DIFFICULTIES[room_snapshot.difficulty]} · {self._char_count} ký tự"
            ),
            font=(self._family, 10), anchor="w",
        )
        theme_widget(sub_lbl, bg="BACKGROUND", fg="MUTED")
        sub_lbl.pack(fill="x", pady=(2, 0))
        self.leave_button = ttk.Button(
            header, text="Rời phòng", command=self._on_leave, style="Secondary.TButton",
        )
        self.leave_button.pack(side="right", anchor="n", pady=(4, 0))

        banner = tk.Frame(self, highlightthickness=1)
        theme_widget(banner, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        banner.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self._banner_accent = tk.Frame(banner, width=5)
        theme_widget(self._banner_accent, bg="BLUE")
        self._banner_accent.pack(side="left", fill="y")
        banner_body = tk.Frame(banner)
        theme_widget(banner_body, bg="SURFACE")
        banner_body.pack(side="left", fill="both", expand=True, padx=16, pady=7)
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
            font=(self._family, 20, "bold"), padx=16, pady=6, anchor="center",
        )
        theme_widget(self._timer_widget, bg="BLUE_SOFT", fg="BLUE")
        self._timer_widget.pack()

        canvas_box = tk.Frame(self, highlightthickness=1)
        theme_widget(canvas_box, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        canvas_box.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        self.canvas = RaceCanvas(
            canvas_box,
            members=room_snapshot.members,
            identity_id=self._identity_id,
            font_family=self._family,
            borderless=True,
        )
        if self.canvas.needs_scroll:
            canvas_scroll = ttk.Scrollbar(canvas_box, orient="vertical", command=self.canvas.yview)
            self.canvas.configure(yscrollcommand=canvas_scroll.set)
            canvas_scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        card = tk.Frame(self, highlightthickness=1)
        theme_widget(card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        card.grid(row=3, column=0, sticky="nsew")
        body = tk.Frame(card)
        theme_widget(body, bg="SURFACE")
        body.pack(fill="both", expand=True, padx=16, pady=8)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1, minsize=62)

        passage_lbl = tk.Label(
            body, text="Đoạn văn thi đấu",
            font=(self._family, 10, "bold"), anchor="w",
        )
        theme_widget(passage_lbl, bg="SURFACE", fg="TEXT")
        passage_lbl.grid(row=0, column=0, sticky="ew", pady=(0, 3))

        target_box = tk.Frame(body)
        theme_widget(target_box, bg="SURFACE")
        target_box.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        self.target_text = tk.Text(
            target_box, height=2, wrap="word",
            font=(self._family, 12), relief="flat", padx=12, pady=5,
            highlightthickness=1,
        )
        theme_widget(self.target_text, bg="SURFACE_ALT", fg="MUTED", highlightbackground="BORDER", highlightcolor="BORDER")
        self.target_text.insert("1.0", text_content)
        theme_text_tag(self.target_text, "correct", foreground="SUCCESS", background="SUCCESS_BG")
        theme_text_tag(self.target_text, "wrong", foreground="ERROR", background="ERROR_BG")
        theme_text_tag(self.target_text, "pending", foreground="MUTED", background="SURFACE_ALT")
        self.target_text.tag_add("pending", "1.0", "end-1c")
        self.target_text.configure(state="disabled")
        target_scroll = ttk.Scrollbar(target_box, orient="vertical", command=self.target_text.yview)
        self.target_text.configure(yscrollcommand=target_scroll.set)
        target_scroll.pack(side="right", fill="y")
        self.target_text.pack(side="left", fill="x", expand=True)

        self._hint_label = tk.Label(
            body, textvariable=self.hint_var,
            font=(self._family, 9), anchor="w",
        )
        theme_widget(self._hint_label, bg="SURFACE", fg="MUTED")
        self._hint_label.grid(row=2, column=0, sticky="ew", pady=(0, 4))

        typing_box = tk.Frame(body)
        theme_widget(typing_box, bg="SURFACE")
        typing_box.grid(row=3, column=0, sticky="nsew")
        self.typing_input = tk.Text(
            typing_box, height=2, wrap="word",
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

        action_row = tk.Frame(body)
        theme_widget(action_row, bg="SURFACE")
        action_row.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        self.finish_button = ttk.Button(
            action_row,
            text="Hoàn thành",
            command=self._submit_finish,
            style="Connect.TButton",
            state="disabled",
        )
        self.finish_button.pack(side="right")

        # Keep IME composition & caret untouched: schedule evaluation on idle after keystrokes.
        self.typing_input.bind("<KeyRelease>", self._schedule_evaluate)
        self.typing_input.bind("<<Modified>>", self._on_modified)
        self.typing_input.bind("<Control-Return>", lambda _event: (self._submit_finish(), "break")[1])
        for sequence in ("<<Paste>>", "<Control-v>", "<Control-V>", "<Shift-Insert>"):
            self.typing_input.bind(sequence, self._block_paste)

        err_lbl = tk.Label(
            self, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(err_lbl, bg="BACKGROUND", fg="ERROR")
        err_lbl.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        theme_hook(self, "refresh_theme")

    def refresh_theme(self) -> None:
        self._apply_state_colors()

    def _apply_state_colors(self) -> None:
        p = get_palette()
        if self._state_tone == "SUCCESS":
            self._banner_label.configure(fg=p.SUCCESS)
            self._banner_accent.configure(bg=p.SUCCESS)
            self._timer_chip.configure(bg=p.SUCCESS_BG, highlightbackground=p.SUCCESS_BORDER)
            self._timer_widget.configure(fg=p.SUCCESS, bg=p.SUCCESS_BG)
        else:
            self._banner_label.configure(fg=p.BLUE)
            self._banner_accent.configure(bg=p.BLUE)
            self._timer_chip.configure(bg=p.BLUE_SOFT, highlightbackground=p.BLUE_LIGHT)
            self._timer_widget.configure(fg=p.BLUE, bg=p.BLUE_SOFT)
        if self._started and not self._completed and not self._finished:
            self.typing_input.configure(highlightbackground=p.BLUE, highlightcolor=p.BLUE, highlightthickness=2)
        else:
            self.typing_input.configure(highlightbackground=p.BORDER, highlightcolor=p.BLUE, highlightthickness=1)
        self._hint_label.configure(fg=p.SUCCESS if self._can_finish else p.MUTED)

    def _block_paste(self, _event: tk.Event) -> str:
        self.message.set("Không được phép dán văn bản khi đang thi đấu.")
        return "break"

    def _on_modified(self, _event: tk.Event) -> None:
        if self.typing_input.edit_modified():
            self.typing_input.edit_modified(False)
            self._schedule_evaluate()

    def _schedule_evaluate(self, _event: tk.Event | None = None) -> None:
        if self._eval_scheduled or not self._started or self._completed or self._finished:
            return
        self._eval_scheduled = True
        self.after_idle(self._evaluate_input)

    def _evaluate_input(self) -> None:
        self._eval_scheduled = False
        if not self._started or self._completed or self._finished:
            return
        raw_typed = self.typing_input.get("1.0", "end-1c")
        elapsed = (
            max(0.0, time.monotonic() - self._go_monotonic)
            if self._go_monotonic is not None else 0.0
        )
        snap = self._typing.evaluate(raw_typed, elapsed_seconds=elapsed)
        self._apply_target_tags(snap)
        self._can_finish = snap.can_finish
        self.metrics_var.set(format_typing_metrics(snap))
        p = get_palette()
        hint_text, is_ready, warning = describe_typing_feedback(
            snap,
            ready_hint="Đã sẵn sàng nộp bài! Bấm nút Hoàn thành (hoặc Ctrl+Enter) để nộp bài.",
        )
        self.hint_var.set(hint_text)
        self._hint_label.configure(fg=p.SUCCESS if is_ready else p.MUTED)
        self.message.set(warning)
        self._sync_controls()

        to_send = self._limiter.update(snap.correct_chars)
        if to_send is not None and self._on_progress is not None:
            self._on_progress(self.race_id, to_send)
        elif self._limiter.has_pending:
            self._schedule_progress_flush()

    def _apply_target_tags(self, snap: TypingSnapshot) -> None:
        self.target_text.configure(state="normal")
        for tag in ("correct", "wrong", "pending"):
            self.target_text.tag_remove(tag, "1.0", "end")
        for status, start, end in group_status_runs(snap.statuses):
            self.target_text.tag_add(status, f"1.0 + {start} chars", f"1.0 + {end} chars")
        self.target_text.configure(state="disabled")

    def _schedule_progress_flush(self) -> None:
        if self._flush_after_id is not None:
            return
        self._flush_after_id = self.after(205, self._flush_progress)

    def _flush_progress(self) -> None:
        self._flush_after_id = None
        if not self._started or self._completed or self._finished:
            return
        value = self._limiter.flush()
        if value is not None and self._on_progress is not None:
            self._on_progress(self.race_id, value)

    def _submit_finish(self) -> None:
        if (
            not self._started
            or self._completed
            or self._finished
            or self._submitting_finish
            or self._busy
            or not self._can_finish
            or self._on_finish is None
        ):
            return
        content = self._typing.evaluate(
            self.typing_input.get("1.0", "end-1c"),
            elapsed_seconds=1.0,
        ).normalized_typed
        self._submitting_finish = True
        self._limiter.stop()
        self._sync_controls()
        self.message.set("")
        self._on_finish(self.race_id, content)

    def set_countdown(self, seconds: int) -> None:
        if self._started or self._finished:
            return
        self._state_tone = "BLUE"
        self.status_banner.set(f"Chuẩn bị xuất phát: {seconds}")
        self.timer_label.set(f"{seconds}s")
        self._apply_state_colors()

    def set_go(self, time_limit_seconds: int) -> None:
        if self._finished:
            return
        self._started = True
        self._state_tone = "SUCCESS"
        now = time.monotonic()
        self._go_monotonic = now
        self._deadline_monotonic = now + max(0, time_limit_seconds)
        self.status_banner.set("GO! Bắt đầu gõ")
        self.hint_var.set("Đã mở khóa nhập liệu. Gõ tới từ cuối cùng và bấm Hoàn thành.")
        self._apply_state_colors()
        self._sync_controls()
        self.typing_input.focus_set()
        self._tick_race_timer()

    def update_progress(self, players: Sequence[RacePlayerProgress]) -> None:
        self.canvas.update_players(players)

    def handle_finish_accepted(self, result: RaceResultItem, *, mistakes_text: str = "") -> None:
        self._submitting_finish = False
        self._completed = True
        self._state_tone = "SUCCESS"
        self._limiter.stop()
        self.status_banner.set(f"Hoàn thành! Hạng #{result.rank}")
        mistake_suffix = f" · Ký tự hay sai: {mistakes_text}" if mistakes_text else ""
        self.hint_var.set(
            f"Kết quả chính thức: {result.wpm:.2f} WPM · {result.accuracy:.2f}%{mistake_suffix} · "
            "Đang chờ các người chơi khác về đích…"
        )
        self._apply_state_colors()
        self._hint_label.configure(fg=get_palette().MUTED)
        self._sync_controls()

    def handle_finish_rejected(self, message: str) -> None:
        self._submitting_finish = False
        if not self._completed and not self._finished:
            self._limiter = ProgressLimiter()
        self.message.set(message)
        self._sync_controls()

    def set_finished(self, summary: str = "Cuộc đua đã kết thúc.") -> None:
        self._finished = True
        self._submitting_finish = False
        self._limiter.stop()
        self._cancel_timers()
        self._hint_label.configure(fg=get_palette().MUTED)
        self.status_banner.set("Đã kết thúc")
        self.hint_var.set(summary)
        self._apply_state_colors()
        self._sync_controls()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_controls()

    def _sync_controls(self) -> None:
        can_type = self._started and not self._completed and not self._finished and not self._submitting_finish
        self.typing_input.configure(state="normal" if can_type else "disabled")
        can_finish = can_type and self._can_finish and not self._busy
        self.finish_button.configure(
            state="normal" if can_finish else "disabled",
            style="Success.TButton" if can_finish else "Connect.TButton",
        )
        self.leave_button.configure(state="disabled" if self._busy else "normal")

    def destroy(self) -> None:
        self._cancel_timers()
        super().destroy()
        release_widget_refs(self)

    def _cancel_timers(self) -> None:
        if self._timer_after_id is not None:
            self.after_cancel(self._timer_after_id)
            self._timer_after_id = None
        if self._flush_after_id is not None:
            self.after_cancel(self._flush_after_id)
            self._flush_after_id = None

    def _tick_race_timer(self) -> None:
        self._timer_after_id = None
        if self._finished or self._deadline_monotonic is None:
            return
        remaining = max(0, math.ceil(self._deadline_monotonic - time.monotonic()))
        self.timer_label.set(f"{remaining}s")
        if remaining > 0:
            self._timer_after_id = self.after(250, self._tick_race_timer)
