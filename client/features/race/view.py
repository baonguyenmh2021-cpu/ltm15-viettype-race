"""Tkinter multiplayer race screen: Canvas, NFC color-tagged text, and manual FINISH."""

import math
import time
import tkinter as tk
from collections.abc import Callable, Sequence
from tkinter import ttk

from client.features.race.race_canvas import RaceCanvas
from client.features.race.typing_engine import TypingEngine, TypingSnapshot
from client.network.progress_limiter import ProgressLimiter
from client.ui.theme import BACKGROUND, BLUE, BORDER, ERROR, MUTED, SUCCESS, SURFACE, TEXT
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
        super().__init__(parent, bg=BACKGROUND)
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
            self, value=f"Tạm tính: 0.0 WPM · 100.0% · 0/{self._typing.target_length}",
        )
        self.hint_var = tk.StringVar(
            self, value="Đang đếm ngược. Ô nhập sẽ tự mở khi có hiệu lệnh GO.",
        )
        self.message = tk.StringVar(self)

        self._build(room_snapshot, text_content)

    def _build(self, room_snapshot: RoomSnapshot, text_content: str) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        header = tk.Frame(self, bg=BACKGROUND)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        heading = tk.Frame(header, bg=BACKGROUND)
        heading.pack(side="left", fill="x", expand=True)
        tk.Label(
            heading, text=room_snapshot.room_name, bg=BACKGROUND, fg=TEXT,
            font=(self._family, 20, "bold"), anchor="w",
        ).pack(fill="x")
        tk.Label(
            heading,
            text=(
                f"{len(room_snapshot.members)} người chơi · "
                f"{_DIFFICULTIES[room_snapshot.difficulty]} · {self._char_count} ký tự"
            ),
            bg=BACKGROUND, fg=MUTED, font=(self._family, 10), anchor="w",
        ).pack(fill="x", pady=(2, 0))
        self.leave_button = ttk.Button(
            header, text="Rời phòng", command=self._on_leave, style="Secondary.TButton",
        )
        self.leave_button.pack(side="right", anchor="n", pady=(4, 0))

        banner = tk.Frame(
            self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1,
        )
        banner.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        banner_body = tk.Frame(banner, bg=SURFACE)
        banner_body.pack(fill="x", padx=18, pady=10)
        left_info = tk.Frame(banner_body, bg=SURFACE)
        left_info.pack(side="left", fill="x", expand=True)
        self._banner_label = tk.Label(
            left_info, textvariable=self.status_banner, bg=SURFACE, fg=BLUE,
            font=(self._family, 15, "bold"), anchor="w",
        )
        self._banner_label.pack(fill="x")
        tk.Label(
            left_info, textvariable=self.metrics_var, bg=SURFACE, fg=MUTED,
            font=(self._family, 10), anchor="w",
        ).pack(fill="x", pady=(2, 0))
        self._timer_widget = tk.Label(
            banner_body, textvariable=self.timer_label, bg=SURFACE, fg=BLUE,
            font=(self._family, 22, "bold"), anchor="e",
        )
        self._timer_widget.pack(side="right")

        self.canvas = RaceCanvas(
            self,
            members=room_snapshot.members,
            identity_id=self._identity_id,
            font_family=self._family,
        )
        self.canvas.grid(row=2, column=0, sticky="ew", pady=(0, 10))

        card = tk.Frame(
            self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1,
        )
        card.grid(row=3, column=0, sticky="nsew")
        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=18, pady=12)

        tk.Label(
            body, text="Đoạn văn thi đấu", bg=SURFACE, fg=TEXT,
            font=(self._family, 10, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 4))
        self.target_text = tk.Text(
            body, height=3, wrap="word", bg=BACKGROUND, fg=MUTED,
            font=(self._family, 14), relief="flat", padx=12, pady=6,
            highlightbackground=BORDER, highlightthickness=1,
        )
        self.target_text.insert("1.0", text_content)
        self.target_text.tag_configure("correct", foreground=SUCCESS, background="#DCFCE7")
        self.target_text.tag_configure("wrong", foreground=ERROR, background="#FEE2E2")
        self.target_text.tag_configure("pending", foreground=MUTED, background=BACKGROUND)
        self.target_text.tag_add("pending", "1.0", "end-1c")
        self.target_text.configure(state="disabled")
        self.target_text.pack(fill="x", pady=(0, 8))

        self._hint_label = tk.Label(
            body, textvariable=self.hint_var, bg=SURFACE, fg=MUTED,
            font=(self._family, 10), anchor="w",
        )
        self._hint_label.pack(fill="x", pady=(0, 4))

        # Pack the action row on the bottom BEFORE typing_input so the Finish button is never clipped.
        action_row = tk.Frame(body, bg=SURFACE)
        action_row.pack(side="bottom", fill="x", pady=(8, 0))
        self.finish_button = ttk.Button(
            action_row,
            text="Hoàn thành",
            command=self._submit_finish,
            style="Connect.TButton",
            state="disabled",
        )
        self.finish_button.pack(side="right")

        self.typing_input = tk.Text(
            body, height=3, wrap="word", bg=SURFACE, fg=TEXT,
            font=(self._family, 14), relief="flat", padx=12, pady=6,
            highlightbackground=BORDER, highlightthickness=1,
        )
        self.typing_input.configure(state="disabled")
        self.typing_input.pack(fill="both", expand=True)

        # Keep IME composition & caret untouched: schedule evaluation on idle after keystrokes.
        self.typing_input.bind("<KeyRelease>", self._schedule_evaluate)
        self.typing_input.bind("<<Modified>>", self._on_modified)
        self.typing_input.bind("<Control-Return>", lambda _event: (self._submit_finish(), "break")[1])
        for sequence in ("<<Paste>>", "<Control-v>", "<Control-V>", "<Shift-Insert>"):
            self.typing_input.bind(sequence, self._block_paste)

        tk.Label(
            self, textvariable=self.message, bg=BACKGROUND, fg=ERROR,
            font=(self._family, 10), anchor="w",
        ).grid(row=4, column=0, sticky="ew", pady=(8, 0))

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
        self.metrics_var.set(
            f"Tạm tính: {snap.temp_wpm:.1f} WPM · {snap.temp_accuracy:.1f}%"
            f" · {snap.typed_length}/{snap.target_length}"
        )
        if snap.typed_length > snap.target_length:
            self.hint_var.set("Đã mở khóa nhập liệu. Gõ đủ ký tự và bấm Hoàn thành.")
            self._hint_label.configure(fg=MUTED)
            self.message.set(
                f"Đã nhập dư {snap.typed_length - snap.target_length} ký tự. Hãy xóa bớt trước khi Hoàn thành."
            )
        elif snap.can_finish:
            self.hint_var.set("Đã gõ đủ ký tự! Bấm nút Hoàn thành (hoặc Ctrl+Enter) để nộp bài.")
            self._hint_label.configure(fg=SUCCESS)
            self.message.set("")
        else:
            self.hint_var.set("Đã mở khóa nhập liệu. Gõ đủ ký tự và bấm Hoàn thành.")
            self._hint_label.configure(fg=MUTED)
            self.message.set("")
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
        for index, status in enumerate(snap.statuses):
            self.target_text.tag_add(status, f"1.0 + {index} chars", f"1.0 + {index + 1} chars")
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
        self.status_banner.set(f"Chuẩn bị xuất phát: {seconds}")
        self.timer_label.set(f"{seconds}s")
        self._banner_label.configure(fg=BLUE)
        self._timer_widget.configure(fg=BLUE)

    def set_go(self, time_limit_seconds: int) -> None:
        if self._finished:
            return
        self._started = True
        now = time.monotonic()
        self._go_monotonic = now
        self._deadline_monotonic = now + max(0, time_limit_seconds)
        self.status_banner.set("GO! Bắt đầu gõ")
        self.hint_var.set("Đã mở khóa nhập liệu. Gõ đủ ký tự và bấm Hoàn thành.")
        self._banner_label.configure(fg=SUCCESS)
        self._timer_widget.configure(fg=SUCCESS)
        self._sync_controls()
        self.typing_input.focus_set()
        self._tick_race_timer()

    def update_progress(self, players: Sequence[RacePlayerProgress]) -> None:
        self.canvas.update_players(players)

    def handle_finish_accepted(self, result: RaceResultItem) -> None:
        self._submitting_finish = False
        self._completed = True
        self._limiter.stop()
        self.status_banner.set(f"Hoàn thành! Hạng #{result.rank}")
        self._hint_label.configure(fg=MUTED)
        self.hint_var.set(
            f"Kết quả chính thức: {result.wpm:.2f} WPM · {result.accuracy:.2f}% · "
            "Đang chờ các người chơi khác về đích…"
        )
        self._banner_label.configure(fg=SUCCESS)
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
        self._hint_label.configure(fg=MUTED)
        self.status_banner.set("Đã kết thúc")
        self.hint_var.set(summary)
        self._sync_controls()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_controls()

    def _sync_controls(self) -> None:
        can_type = self._started and not self._completed and not self._finished and not self._submitting_finish
        self.typing_input.configure(state="normal" if can_type else "disabled")
        self.finish_button.configure(
            state="normal" if (can_type and self._can_finish and not self._busy) else "disabled"
        )
        self.leave_button.configure(state="disabled" if self._busy else "normal")

    def destroy(self) -> None:
        self._cancel_timers()
        super().destroy()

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
