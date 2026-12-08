"""Tkinter tests for RaceView, RaceCanvas, and ResultView."""

import tkinter as tk
import unittest

from client.features.race.result_view import ResultView
from client.features.race.view import RaceView
from common.enums import Difficulty, ParticipantState, RaceState, Role, RoomState
from common.models import (
    RacePlayerProgress,
    RaceResultItem,
    RaceResultSnapshot,
    RoomMember,
    RoomSnapshot,
)


class TestRaceView(unittest.TestCase):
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

    def test_typing_locked_until_go_tags_colors_and_enables_manual_finish(self) -> None:
        text = "Buổi sáng trên phố cổ thật trong lành."
        snapshot = RoomSnapshot(
            room_id="r1",
            state=RoomState.COUNTDOWN,
            members=(RoomMember("s1", "An", True), RoomMember("s2", "Bình", True)),
            host_id="s1",
            capacity=4,
            difficulty=Difficulty.EASY,
            room_name="Phòng thi",
        )
        progress_sent: list[tuple[str, int]] = []
        finish_sent: list[tuple[str, str]] = []
        view = RaceView(
            self.root,
            room_snapshot=snapshot,
            race_id="race1",
            text_content=text,
            char_count=len(text),
            identity_id="s1",
            font_family="TkDefaultFont",
            on_leave=lambda: None,
            on_progress=lambda rid, c: progress_sent.append((rid, c)),
            on_finish=lambda rid, content: finish_sent.append((rid, content)),
        )
        self.addCleanup(view.destroy)

        self.assertEqual(str(view.typing_input.cget("state")), "disabled")
        self.assertEqual(str(view.finish_button.cget("state")), "disabled")
        view.set_countdown(2)
        self.assertEqual(view.timer_label.get(), "2s")

        view.set_go(180)
        self.assertEqual(str(view.typing_input.cget("state")), "normal")
        self.assertEqual(view.status_banner.get(), "GO! Bắt đầu gõ")

        # Partial typing with one typo -> finish button remains disabled, tags applied.
        view.typing_input.insert("1.0", "Buổi x")
        view._evaluate_input()
        self.assertEqual(str(view.finish_button.cget("state")), "disabled")
        self.assertIn("1.0", str(view.target_text.tag_ranges("correct")[0]))
        self.assertTrue(view.target_text.tag_ranges("wrong"))
        self.assertEqual(progress_sent, [("race1", 5)])

        # Full exact length -> manual finish enabled and submits content.
        view.typing_input.delete("1.0", "end")
        view.typing_input.insert("1.0", text)
        view._evaluate_input()
        self.assertEqual(str(view.finish_button.cget("state")), "normal")

        view.finish_button.invoke()
        self.assertEqual(finish_sent, [("race1", text)])
        self.assertEqual(str(view.typing_input.cget("state")), "disabled")

        # Rejected finish re-opens typing when still racing.
        view.handle_finish_rejected("Thử lại")
        self.assertEqual(str(view.typing_input.cget("state")), "normal")

        # Accepted finish locks typing and updates banner.
        view.handle_finish_accepted(
            RaceResultItem("s1", "An", 1, 60.0, 100.0, 12000, ParticipantState.COMPLETED),
        )
        self.assertEqual(str(view.typing_input.cget("state")), "disabled")
        self.assertIn("#1", view.status_banner.get())

        # Canvas accepts RACE progress snapshots cleanly.
        view.update_progress([
            RacePlayerProgress("s1", "An", len(text), 100.0, ParticipantState.COMPLETED),
            RacePlayerProgress("s2", "Bình", 10, 26.3, ParticipantState.RACING),
        ])

    def test_result_view_displays_ranks_save_status_and_host_replay(self) -> None:
        replayed = []
        result = RaceResultSnapshot(
            race_id="race1",
            state=RaceState.FINISHED,
            results=(
                RaceResultItem("s1", "An", 1, 55.5, 96.0, 15000, ParticipantState.COMPLETED),
                RaceResultItem("s2", "Bình", None, None, None, None, ParticipantState.DNF),
            ),
        )
        view = ResultView(
            self.root,
            room_id="r1",
            room_name="Phòng 1",
            result=result,
            identity_id="s1",
            role=Role.PLAYER,
            is_host=True,
            font_family="TkDefaultFont",
            on_replay=lambda: replayed.append(True),
            on_leave=lambda: None,
        )
        self.addCleanup(view.destroy)

        rows = [view.table.item(item, "values") for item in view.table.get_children()]
        self.assertEqual(rows[0], ("#1", "An (Bạn)", "Hoàn thành", "55.50", "96.00%", "15.00s"))
        self.assertEqual(rows[1], ("—", "Bình", "DNF", "—", "—", "—"))
        self.assertEqual(str(view.replay_button.cget("state")), "normal")
        view.replay_button.invoke()
        self.assertEqual(replayed, [True])

        view.set_save_status("SAVED")
        self.assertIn("Đã lưu", view.save_status_var.get())

        view.set_host(False)
        self.assertEqual(str(view.replay_button.cget("state")), "disabled")

    def test_finish_button_remains_visible_at_compact_window_height(self) -> None:
        self.root.geometry("960x640")
        snapshot = RoomSnapshot(
            room_id="r1",
            state=RoomState.RACING,
            members=(RoomMember("s1", "An", True), RoomMember("s2", "Bình", True)),
            host_id="s1",
            capacity=4,
            difficulty=Difficulty.EASY,
            room_name="Phòng thi",
        )
        view = RaceView(
            self.root,
            room_snapshot=snapshot,
            race_id="race1",
            text_content="Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát.",
            char_count=81,
            identity_id="s1",
            font_family="Segoe UI",
            on_leave=lambda: None,
        )
        self.addCleanup(view.destroy)
        view.pack(fill="both", expand=True)
        self.root.update_idletasks()
        self.assertGreater(view.finish_button.winfo_height(), 0)
        btn_bottom = view.finish_button.winfo_rooty() + view.finish_button.winfo_height()
        view_bottom = view.winfo_rooty() + view.winfo_height()
        self.assertLessEqual(btn_bottom, view_bottom)

    def test_extra_char_in_earlier_word_allows_finish_and_keeps_later_words_correct(self) -> None:
        text = "Tiếng Việt có dấu đẹp lắm."
        snapshot = RoomSnapshot(
            room_id="r1",
            state=RoomState.COUNTDOWN,
            members=(RoomMember("s1", "An", True), RoomMember("s2", "Bình", True)),
            host_id="s1",
            capacity=4,
            difficulty=Difficulty.EASY,
            room_name="Phòng từ",
        )
        finish_sent: list[tuple[str, str]] = []
        view = RaceView(
            self.root,
            room_snapshot=snapshot,
            race_id="race2",
            text_content=text,
            char_count=len(text),
            identity_id="s1",
            font_family="TkDefaultFont",
            on_leave=lambda: None,
            on_finish=lambda rid, content: finish_sent.append((rid, content)),
        )
        self.addCleanup(view.destroy)
        view.set_go(180)

        typed = "Tiếngg  Việt có dấu đẹp lắm."
        view.typing_input.insert("1.0", typed)
        view._evaluate_input()
        self.assertEqual(view.message.get(), "")
        self.assertEqual(str(view.finish_button.cget("state")), "normal")
        self.assertIn("6/6 từ", view.metrics_var.get())
        self.assertEqual(
            tuple(str(idx) for idx in view.target_text.tag_ranges("correct")),
            ("1.0", f"1.{len(text)}"),
        )

        # Typing an extra word triggers extra-word warning and disables Finish.
        view.typing_input.insert("end", " thêm")
        view._evaluate_input()
        self.assertEqual(str(view.finish_button.cget("state")), "disabled")
        self.assertIn("dư 1 từ", view.message.get())

        # Remove extra word and submit.
        view.typing_input.delete("1.0", "end")
        view.typing_input.insert("1.0", typed)
        view._evaluate_input()
        view.finish_button.invoke()
        self.assertEqual(finish_sent, [("race2", typed)])


if __name__ == "__main__":
    unittest.main()
