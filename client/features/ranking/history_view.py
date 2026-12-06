"""Personal Race History view (UI-11) with status filter and match detail dialog."""

import logging
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from tkinter import messagebox, ttk

from client.features.ranking.controller import (
    HistoryEntry, HistoryPage, RaceDetail, RankingController, RankingError,
)
from client.ui.theme import (
    ERROR, MUTED, configure_zebra_tags, release_widget_refs, resolve_theme_color, theme_hook,
    theme_tree_tag, theme_widget,
)
from common.enums import ParticipantState
from common.error_codes import ErrorCode


LOGGER = logging.getLogger(__name__)
_VIETNAM_TZ = timezone(timedelta(hours=7))
_STATUS_OPTIONS = {
    "Tất cả": None,
    "Hoàn thành (COMPLETED)": ParticipantState.COMPLETED,
    "Bỏ cuộc / Hết giờ (DNF)": ParticipantState.DNF,
}


def _format_local_time(iso_utc: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        return dt.astimezone(_VIETNAM_TZ).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return iso_utc


class HistoryView(tk.Frame):
    """Display paginated personal race history and race detail lookup."""

    def __init__(
        self,
        parent: tk.Widget,
        controller: RankingController,
        *,
        font_family: str,
        submit: Callable,
        on_login_screen: Callable[[str], None],
        on_leave: Callable[[str, bool], None],
    ) -> None:
        super().__init__(parent)
        theme_widget(self, bg="BACKGROUND")
        self._controller = controller
        self._family = font_family
        self._submit = submit
        self._on_login_screen = on_login_screen
        self._on_leave = on_leave
        self._busy = False
        self._page: HistoryPage | None = None
        self._status_filter: ParticipantState | None = None
        self._entries_by_id: dict[str, HistoryEntry] = {}

        self.status_var = tk.StringVar(self, value="Tất cả")
        self.message = tk.StringVar(self)
        self.page_label = tk.StringVar(self)
        self._feedback_kind = "MUTED"

        self._build()
        self.set_busy(False)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self)
        theme_widget(header, bg="BACKGROUND")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        hdr_lbl = tk.Label(
            header, text="Lịch sử thi đấu",
            font=(self._family, 22, "bold"), anchor="w",
        )
        theme_widget(hdr_lbl, bg="BACKGROUND", fg="TEXT")
        hdr_lbl.pack(side="left", fill="x", expand=True)
        self.status_picker = ttk.Combobox(
            header, textvariable=self.status_var, values=tuple(_STATUS_OPTIONS),
            state="readonly", width=24,
        )
        self.status_picker.pack(side="right", padx=(8, 0))
        self.status_picker.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.refresh_button = ttk.Button(
            header, text="Làm mới", style="Secondary.TButton", command=self.refresh,
        )
        self.refresh_button.pack(side="right")

        card = tk.Frame(self, highlightthickness=1)
        theme_widget(card, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        card.grid(row=1, column=0, sticky="nsew")
        body = tk.Frame(card)
        theme_widget(body, bg="SURFACE")
        body.pack(fill="both", expand=True, padx=18, pady=16)

        columns = (
            ("date", "Thời gian", 130, False),
            ("title", "Đoạn văn", 170, True),
            ("difficulty", "Độ khó", 85, False),
            ("rank", "Hạng", 65, False),
            ("wpm", "WPM", 80, False),
            ("accuracy", "Accuracy", 90, False),
            ("status", "Trạng thái", 105, False),
        )
        table_box = tk.Frame(body)
        theme_widget(table_box, bg="SURFACE")
        table_box.pack(fill="both", expand=True)
        self.table = ttk.Treeview(
            table_box,
            columns=[c[0] for c in columns],
            show="headings",
            style="Servers.Treeview",
            selectmode="browse",
        )
        for key, label, width, stretch in columns:
            self.table.heading(key, text=label, anchor="w")
            self.table.column(key, width=width, minwidth=width, stretch=stretch)
        configure_zebra_tags(self.table)
        theme_tree_tag(self.table, "completed", foreground="SUCCESS")
        theme_tree_tag(self.table, "dnf", foreground="ERROR")
        self.table.bind("<<TreeviewSelect>>", lambda _: self.set_busy(self._busy))
        self.table.bind("<Double-1>", lambda _: self._open_detail())
        scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

        footer = tk.Frame(body)
        theme_widget(footer, bg="SURFACE")
        footer.pack(fill="x", pady=(12, 0))
        self.detail_button = ttk.Button(
            footer, text="Xem chi tiết", style="Connect.TButton", command=self._open_detail,
        )
        self.detail_button.pack(side="left", padx=(0, 12))
        self._feedback = tk.Label(
            footer, textvariable=self.message,
            font=(self._family, 10), anchor="w",
        )
        theme_widget(self._feedback, bg="SURFACE", fg="MUTED")
        self._feedback.pack(side="left")
        self.next_button = ttk.Button(
            footer, text="Trang sau", style="Secondary.TButton", command=lambda: self._move(1),
        )
        self.next_button.pack(side="right")
        self.previous_button = ttk.Button(
            footer, text="Trang trước", style="Secondary.TButton", command=lambda: self._move(-1),
        )
        self.previous_button.pack(side="right", padx=(8, 6))
        pg_lbl = tk.Label(footer, textvariable=self.page_label, font=(self._family, 10))
        theme_widget(pg_lbl, bg="SURFACE", fg="MUTED")
        pg_lbl.pack(side="right")
        theme_hook(self, "refresh_theme")

    def refresh_theme(self) -> None:
        self._feedback.configure(fg=resolve_theme_color(self._feedback_kind))

    def destroy(self) -> None:
        super().destroy()
        release_widget_refs(self)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.configure(state="disabled" if busy else "normal")
        self.status_picker.configure(state="disabled" if busy else "readonly")
        has_sel = not busy and bool(self.table.selection())
        self.detail_button.configure(state="normal" if has_sel else "disabled")
        page = self._page
        can_back = not busy and page is not None and page.page > 1
        can_fwd = not busy and page is not None and page.page * page.page_size < page.total
        self.previous_button.configure(state="normal" if can_back else "disabled")
        self.next_button.configure(state="normal" if can_fwd else "disabled")

    def refresh(self) -> None:
        status = _STATUS_OPTIONS.get(self.status_var.get())
        self._load(1, status)

    def _move(self, offset: int) -> None:
        if self._page is not None:
            self._load(self._page.page + offset, self._status_filter)

    def _load(self, page: int, status: ParticipantState | None) -> None:
        if self._busy:
            return
        self._status_filter = status
        self._set_message("Đang tải lịch sử thi đấu…")
        controller = self._controller

        def display(result: HistoryPage) -> None:
            self._page = result
            self._entries_by_id.clear()
            self.table.delete(*self.table.get_children())
            for idx, entry in enumerate(result.entries):
                self._entries_by_id[entry.race_id] = entry
                row_tag = "even" if idx % 2 else "odd"
                if entry.status is ParticipantState.COMPLETED:
                    rank_s = str(entry.rank) if entry.rank is not None else "—"
                    wpm_s = f"{entry.wpm:.2f}" if entry.wpm is not None else "—"
                    acc_s = f"{entry.accuracy:.1f}%" if entry.accuracy is not None else "—"
                    tag = "completed"
                else:
                    rank_s, wpm_s, acc_s, tag = "—", "—", "—", "dnf"
                self.table.insert(
                    "", "end", iid=entry.race_id,
                    values=(
                        _format_local_time(entry.ended_at),
                        entry.title,
                        entry.difficulty.value,
                        rank_s,
                        wpm_s,
                        acc_s,
                        entry.status.value,
                    ),
                    tags=(row_tag, tag),
                )
            self.page_label.set(f"Trang {result.page} · {result.total} trận")
            self._set_message("" if result.entries else "Chưa có lịch sử thi đấu.")

        self._submit(
            lambda: controller.get_history(page=page, status=status),
            display,
            on_error=self._failure,
        )

    def _open_detail(self) -> None:
        selection = self.table.selection()
        if self._busy or not selection:
            return
        race_id = selection[0]
        self._set_message("Đang tải chi tiết trận…")
        controller = self._controller

        def show_detail(detail: RaceDetail) -> None:
            self._set_message("")
            lines = [
                f"Mã trận: {detail.race_id}",
                f"Đoạn văn: {detail.title} ({detail.difficulty.value}, {detail.total_chars} ký tự)",
                f"Phiên bản văn bản: {detail.text_version_id}",
                f"Số người tham gia: {detail.participant_count}",
                f"Trạng thái: {detail.status.value}",
            ]
            if detail.status is ParticipantState.COMPLETED:
                lines.extend([
                    f"Thứ hạng: #{detail.rank}",
                    f"Ký tự đúng: {detail.correct_chars}/{detail.total_chars}",
                    f"Tốc độ: {detail.wpm:.2f} WPM",
                    f"Chính xác: {detail.accuracy:.2f}%",
                    f"Thời gian hoàn thành: {detail.duration_ms / 1000:.2f}s",
                ])
            else:
                lines.append(f"Lý do DNF: {detail.dnf_reason or '—'}")
            lines.append(f"Kết thúc lúc: {_format_local_time(detail.ended_at)}")
            messagebox.showinfo("Chi tiết trận đấu", "\n".join(lines), parent=self.winfo_toplevel())

        self._submit(lambda: controller.get_race_detail(race_id), show_detail, on_error=self._failure)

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
            LOGGER.error("History query failed: %s", type(error).__name__)
            self._set_message("Không tải được lịch sử thi đấu.", ERROR)
