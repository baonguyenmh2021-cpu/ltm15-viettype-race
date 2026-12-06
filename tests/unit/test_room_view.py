"""Tkinter tests for the Waiting Room view (UI-06)."""

import tkinter as tk
import unittest

from client.features.room.view import RoomView
from common.enums import Difficulty, RoomState
from common.models import RoomMember, RoomSnapshot


def _snapshot(
    *,
    host_id: str = "s1",
    state: RoomState = RoomState.WAITING,
    difficulty: Difficulty = Difficulty.EASY,
    wait_remaining_ms: int | None = None,
    members: tuple[RoomMember, ...] | None = None,
) -> RoomSnapshot:
    if members is None:
        members = (
            RoomMember("s1", "Hằng", False),
            RoomMember("s2", "Huyền", False),
        )
    return RoomSnapshot(
        room_id="room-01",
        state=state,
        members=members,
        host_id=host_id,
        capacity=4,
        difficulty=difficulty,
        room_name="Đua LAN",
        wait_remaining_ms=wait_remaining_ms,
    )


class TestRoomView(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.root = tk.Tk()
        except tk.TclError as error:
            raise unittest.SkipTest(f"Tk display unavailable: {error}") from error
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "root"):
            cls.root.destroy()

    def _create_view(self, snapshot: RoomSnapshot, *, identity_id: str = "s1"):
        events: list[tuple[str, object]] = []
        view = RoomView(
            self.root,
            snapshot,
            identity_id=identity_id,
            font_family="TkDefaultFont",
            on_leave=lambda: events.append(("leave", None)),
            on_ready=lambda ready: events.append(("ready", ready)),
            on_difficulty=lambda diff: events.append(("difficulty", diff)),
        )
        self.addCleanup(view.destroy)
        return view, events

    def test_displays_members_ready_statuses_and_count(self) -> None:
        snapshot = _snapshot(
            members=(
                RoomMember("s1", "Hằng", True),
                RoomMember("s2", "Huyền", False),
            )
        )
        view, _ = self._create_view(snapshot, identity_id="s1")

        rows = [view.members.item(item, "values") for item in view.members.get_children()]
        self.assertEqual(
            rows,
            [
                ("Hằng (Bạn)", "Chủ phòng", "Sẵn sàng"),
                ("Huyền", "Thành viên", "Chưa sẵn sàng"),
            ],
        )
        self.assertEqual(view.ready_summary.get(), "1/2 đã sẵn sàng")
        self.assertEqual(view.occupancy.get(), "2/4 người · Dễ · Đang chờ")

    def test_ready_button_toggles_and_apply_ready_updates_label(self) -> None:
        view, events = self._create_view(_snapshot(), identity_id="s2")
        self.assertEqual(view.ready_button.cget("text"), "Sẵn sàng")
        view.ready_button.invoke()
        self.assertEqual(events, [("ready", True)])

        view.apply_ready(True)
        self.assertEqual(view.ready_button.cget("text"), "Hủy sẵn sàng")
        self.assertEqual(view.ready_summary.get(), "1/2 đã sẵn sàng")
        view.ready_button.invoke()
        self.assertEqual(events, [("ready", True), ("ready", False)])

    def test_difficulty_picker_is_host_only_and_resets_when_rejected(self) -> None:
        host_view, host_events = self._create_view(_snapshot(host_id="s1"), identity_id="s1")
        self.assertEqual(str(host_view.difficulty_picker.cget("state")), "readonly")
        host_view.difficulty_var.set("Khó")
        host_view._on_difficulty_selected(tk.Event())
        self.assertEqual(host_events, [("difficulty", Difficulty.HARD)])
        host_view.reset_difficulty_selection()
        self.assertEqual(host_view.difficulty_var.get(), "Dễ")

        member_view, member_events = self._create_view(_snapshot(host_id="s1"), identity_id="s2")
        self.assertEqual(str(member_view.difficulty_picker.cget("state")), "disabled")
        member_view.difficulty_var.set("Khó")
        member_view._on_difficulty_selected(tk.Event())
        self.assertEqual(member_events, [])
        self.assertEqual(member_view.difficulty_var.get(), "Dễ")

    def test_wait_status_and_state_control_gating(self) -> None:
        solo = _snapshot(members=(RoomMember("s1", "Hằng", False),))
        view, _ = self._create_view(solo, identity_id="s1")
        self.assertEqual(view.wait_status.get(), "Chờ người chơi")

        view.display(_snapshot(wait_remaining_ms=29_200))
        self.assertEqual(view.wait_status.get(), "30s")

        view.display(_snapshot(state=RoomState.COUNTDOWN))
        self.assertEqual(view.wait_status.get(), "Đếm ngược")
        self.assertEqual(str(view.ready_button.cget("state")), "disabled")
        self.assertEqual(str(view.difficulty_picker.cget("state")), "disabled")

        view.set_busy(True)
        self.assertEqual(str(view.leave_button.cget("state")), "disabled")
        view.set_busy(False)
        self.assertEqual(str(view.leave_button.cget("state")), "normal")
        self.assertEqual(str(view.ready_button.cget("state")), "disabled")
        self.assertEqual(str(view.difficulty_picker.cget("state")), "disabled")


if __name__ == "__main__":
    unittest.main()
