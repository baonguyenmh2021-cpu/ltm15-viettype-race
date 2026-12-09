"""Tkinter Canvas rendering 2-8 multiplayer race lanes from server RACE snapshots."""

import tkinter as tk
from collections.abc import Iterable, Sequence

from client.ui.theme import get_palette, theme_hook, theme_widget
from common.enums import ParticipantState
from common.models import RacePlayerProgress, RoomMember


_LANE_ACCENTS = (
    ("#2563EB", "#DBEAFE", "#1E3A8A"),
    ("#EA580C", "#FFEDD5", "#7C2D12"),
    ("#7C3AED", "#EDE9FE", "#4C1D95"),
    ("#059669", "#D1FAE5", "#064E3B"),
    ("#DC2626", "#FEE2E2", "#7F1D1D"),
    ("#0891B2", "#CFFAFE", "#164E63"),
    ("#DB2777", "#FCE7F3", "#831843"),
    ("#4F46E5", "#E0E7FF", "#312E81"),
)


class RaceCanvas(tk.Canvas):
    """Draw lane tracks and move cars according to server RACE snapshots."""

    _MAX_VISIBLE_HEIGHT = 148

    def __init__(
        self,
        parent: tk.Widget,
        *,
        members: Sequence[RoomMember],
        identity_id: str,
        font_family: str,
        ghost_ids: Iterable[str] = (),
        compact: bool = False,
        borderless: bool = False,
    ) -> None:
        self._compact = compact or len(members) >= 4
        lane_step = 32 if self._compact else 40
        base_pad = 10 if self._compact else 16
        min_height = 68 if self._compact else 112
        self._content_height = max(min_height, len(members) * lane_step + base_pad)
        visible_height = min(self._content_height, self._MAX_VISIBLE_HEIGHT)
        super().__init__(
            parent,
            height=visible_height,
            highlightthickness=0 if borderless else 1,
            yscrollincrement=16,
        )
        if borderless:
            theme_widget(self, bg="SURFACE")
        else:
            theme_widget(self, bg="SURFACE", highlightbackground="BORDER", highlightcolor="BORDER")
        self._family = font_family
        self._identity_id = identity_id
        self._ghost_ids = frozenset(ghost_ids)
        self._players: list[RacePlayerProgress] = [
            RacePlayerProgress(
                id=member.id,
                name=member.name,
                correct_chars=0,
                progress=0.0,
                status=ParticipantState.PENDING_START,
            )
            for member in members
        ]
        self.bind("<Configure>", lambda _event: self._redraw())
        self.bind("<MouseWheel>", self._on_mousewheel)
        theme_hook(self, "_redraw")

    @property
    def needs_scroll(self) -> bool:
        return self._content_height > self._MAX_VISIBLE_HEIGHT

    def _on_mousewheel(self, event: tk.Event) -> None:
        if self._content_height > max(1, self.winfo_height()):
            self.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def update_players(self, players: Sequence[RoomMember] | Sequence[RacePlayerProgress]) -> None:
        self._players = list(players)  # type: ignore[arg-type]
        self._redraw()

    def _redraw(self) -> None:
        p = get_palette()
        is_dark = p.key != "light"
        self.delete("all")
        width = max(self.winfo_width(), 380)
        count = max(len(self._players), 1)
        min_lane = 32 if self._compact else 38
        step = 32 if self._compact else 40
        base_pad = 10 if self._compact else 16
        content_height = max(self.winfo_height(), count * step + base_pad)
        self._content_height = count * min_lane + base_pad
        lane_height = max(min_lane, (content_height - base_pad) // count)
        scroll_height = max(self.winfo_height(), count * lane_height + base_pad)
        self.configure(scrollregion=(0, 0, width, scroll_height))

        track_start = 166 if self._compact else 152
        finish_x = width - 98
        car_width = 34

        for index, player in enumerate(self._players):
            center_y = (
                (5 if self._compact else 8) + index * lane_height + lane_height // 2
            )
            is_ghost = player.id in self._ghost_ids
            is_self = (not is_ghost) and (player.id == self._identity_id)
            if is_ghost:
                color = "#8B5CF6"
                trail_color = "#3B0764" if is_dark else "#EDE9FE"
                label = player.name
            else:
                car_color_base, light_trail, dark_trail = _LANE_ACCENTS[index % len(_LANE_ACCENTS)]
                color = p.BLUE if index == 0 else car_color_base
                trail_color = p.BLUE_SOFT if (index == 0 and is_dark) else (dark_trail if is_dark else light_trail)
                if is_self:
                    label = player.name if player.name == "Bạn" else f"{player.name} (Bạn)"
                else:
                    label = player.name
            max_label = 20 if self._compact else 17
            if len(label) > max_label:
                label = label[:max_label - 1] + "…"

            if is_self:
                pad_y = 13 if self._compact else 16
                self.create_rectangle(
                    8, center_y - pad_y, width - 8, center_y + pad_y,
                    fill=p.RACE_SELF_BG, outline=p.BLUE_LIGHT,
                )

            self.create_oval(
                14, center_y - 4, 22, center_y + 4,
                fill=p.MUTED if player.status is ParticipantState.DNF else color, outline="",
            )
            self.create_text(
                28, center_y, text=label, anchor="w",
                fill=p.BLUE if is_self else p.TEXT,
                font=(self._family, 9, "bold" if is_self else "normal"),
            )

            self.create_rectangle(
                track_start, center_y - 12, finish_x + 12, center_y + 12,
                fill=p.SURFACE_ALT, outline=p.BORDER,
            )
            self.create_line(
                track_start + 6, center_y, finish_x, center_y,
                fill=p.BORDER, dash=(6, 4), width=1,
            )

            if player.status is ParticipantState.COMPLETED:
                ratio = 1.0
            else:
                ratio = max(0.0, min(1.0, player.progress / 100.0))
            usable_span = max(20, finish_x - track_start - car_width)
            car_x = track_start + ratio * usable_span

            if ratio > 0.01 and player.status is not ParticipantState.DNF:
                self.create_rectangle(
                    track_start + 1, center_y - 11, car_x + 4, center_y + 11,
                    fill=trail_color, outline="",
                )

            for row in range(6):
                for col in range(3):
                    fx = finish_x + col * 4
                    fy = center_y - 12 + row * 4
                    fill = p.TEXT if (row + col) % 2 else p.SURFACE
                    self.create_rectangle(fx, fy, fx + 4, fy + 4, fill=fill, outline="")

            car_color = p.MUTED if player.status is ParticipantState.DNF else color
            for wx in (car_x + 5, car_x + 22):
                self.create_oval(wx, center_y - 11, wx + 7, center_y - 6, fill=p.TEXT, outline="")
                self.create_oval(wx, center_y + 6, wx + 7, center_y + 11, fill=p.TEXT, outline="")
            self.create_rectangle(
                car_x, center_y - 8, car_x + car_width, center_y + 8,
                fill=car_color,
                outline=p.TEXT if (is_self or is_ghost) else "",
                width=1,
                dash=(3, 2) if is_ghost else (),
            )
            self.create_rectangle(
                car_x + 9, center_y - 5, car_x + 23, center_y + 5,
                fill=p.SURFACE_ALT if is_ghost else p.SURFACE, outline="",
            )
            self.create_rectangle(
                car_x + car_width - 3, center_y - 6, car_x + car_width, center_y - 2,
                fill="#FDE047", outline="",
            )
            self.create_rectangle(
                car_x + car_width - 3, center_y + 2, car_x + car_width, center_y + 6,
                fill="#FDE047", outline="",
            )

            if player.status is ParticipantState.COMPLETED:
                status_text, status_color = ("✓ Đích PB", color) if is_ghost else ("✓ Về đích", p.SUCCESS)
            elif player.status is ParticipantState.DNF:
                status_text, status_color = "✕ DNF", p.ERROR
            else:
                status_text, status_color = (
                    f"{int(round(player.progress))}%",
                    color if (is_self or is_ghost) else p.MUTED,
                )
            self.create_text(
                width - 14, center_y, text=status_text, anchor="e",
                fill=status_color, font=(self._family, 9, "bold"),
            )
