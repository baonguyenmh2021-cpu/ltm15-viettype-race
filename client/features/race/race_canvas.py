"""Tkinter Canvas rendering 2-8 multiplayer race lanes from server RACE snapshots."""

import tkinter as tk
from collections.abc import Sequence

from client.ui.theme import BACKGROUND, BLUE, BORDER, ERROR, MUTED, SUCCESS, SURFACE, TEXT
from common.enums import ParticipantState
from common.models import RacePlayerProgress, RoomMember


_LANE_COLORS = (
    BLUE,
    "#C86A12",
    "#7C3AED",
    "#059669",
    "#DC2626",
    "#0891B2",
    "#DB2777",
    "#4F46E5",
)


class RaceCanvas(tk.Canvas):
    """Draw lane tracks and move cars according to server RACE snapshots."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        members: Sequence[RoomMember],
        identity_id: str,
        font_family: str,
    ) -> None:
        height = max(110, len(members) * 40 + 16)
        super().__init__(
            parent,
            height=height,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        self._family = font_family
        self._identity_id = identity_id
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

    def update_players(self, players: Sequence[RacePlayerProgress]) -> None:
        self._players = list(players)
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        width = max(self.winfo_width(), 360)
        count = max(len(self._players), 1)
        lane_height = max(36, (max(self.winfo_height(), count * 40 + 16) - 12) // count)

        name_col_end = 132
        track_start = 140
        finish_x = width - 96
        car_width = 28

        for index, player in enumerate(self._players):
            center_y = 14 + index * lane_height + lane_height // 2
            color = _LANE_COLORS[index % len(_LANE_COLORS)]
            is_self = player.id == self._identity_id
            label = f"{player.name} (Bạn)" if is_self else player.name
            if len(label) > 16:
                label = label[:15] + "…"

            self.create_text(
                12, center_y, text=label, anchor="w",
                fill=TEXT if is_self else MUTED,
                font=(self._family, 9, "bold" if is_self else "normal"),
            )

            # Lane road
            self.create_rectangle(
                track_start, center_y - 11, finish_x + 12, center_y + 11,
                fill=BACKGROUND, outline=BORDER,
            )
            self.create_line(
                track_start + 4, center_y, finish_x, center_y,
                fill=BORDER, dash=(5, 4), width=1,
            )
            # Checkered finish strip
            for row in range(4):
                for col in range(2):
                    fx = finish_x + col * 5
                    fy = center_y - 10 + row * 5
                    fill = TEXT if (row + col) % 2 else SURFACE
                    self.create_rectangle(fx, fy, fx + 5, fy + 5, fill=fill, outline="")

            # Position car; COMPLETED always finishes at the finish line (DEC-22).
            if player.status is ParticipantState.COMPLETED:
                ratio = 1.0
            else:
                ratio = max(0.0, min(1.0, player.progress / 100.0))
            usable_span = max(20, finish_x - track_start - car_width)
            car_x = track_start + ratio * usable_span
            car_color = MUTED if player.status is ParticipantState.DNF else color
            self.create_rectangle(
                car_x, center_y - 8, car_x + car_width, center_y + 8,
                fill=car_color, outline="",
            )
            self.create_rectangle(
                car_x + 8, center_y - 4, car_x + 20, center_y + 4,
                fill=SURFACE, outline="",
            )

            # Status / percentage label on the right
            if player.status is ParticipantState.COMPLETED:
                status_text, status_color = "Về đích", SUCCESS
            elif player.status is ParticipantState.DNF:
                status_text, status_color = "DNF", ERROR
            else:
                status_text, status_color = f"{int(round(player.progress))}%", MUTED
            self.create_text(
                width - 12, center_y, text=status_text, anchor="e",
                fill=status_color, font=(self._family, 9, "bold"),
            )
