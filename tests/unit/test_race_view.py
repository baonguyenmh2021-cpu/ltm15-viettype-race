"""Tkinter tests for RaceView, RaceCanvas, and ResultView."""

import tkinter as tk
import unittest

from client.features.race.race_canvas import RaceCanvas
from client.features.race.result_view import ResultView
from client.features.race.view import RaceView
from client.ui.theme import get_palette, set_active_theme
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

    def _render_at_size(self, width: int, height: int) -> None:
        try:
            self.root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.root.geometry(f"{width}x{height}")
        self.root.deiconify()
        self.root.update_idletasks()
        self.root.update()

    def test_finish_button_remains_visible_at_compact_window_height(self) -> None:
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
        self.addCleanup(self.root.withdraw)
        self.addCleanup(view.destroy)
        view.pack(fill="both", expand=True)
        self._render_at_size(960, 640)
        self.assertGreater(view.finish_button.winfo_height(), 0)
        btn_bottom = view.finish_button.winfo_rooty() + view.finish_button.winfo_height()
        view_bottom = view.winfo_rooty() + view.winfo_height()
        self.assertLessEqual(btn_bottom, view_bottom)

    def test_four_and_eight_player_race_view_preserves_typing_input_and_finish_button(self) -> None:
        long_text = (
            "Khi xây dựng ứng dụng đua gõ phím nhiều người chơi qua mạng LAN, "
            "máy chủ đóng vai trò nguồn sự thật duy nhất về thời gian xuất phát "
            "và tiến độ của từng thí sinh trong phòng thi."
        )
        self.addCleanup(self.root.withdraw)
        for player_count in (4, 8):
            members = tuple(RoomMember(f"s{i}", f"Người chơi {i}", True) for i in range(1, player_count + 1))
            snapshot = RoomSnapshot(
                room_id=f"r-{player_count}",
                state=RoomState.RACING,
                members=members,
                host_id="s1",
                capacity=8,
                difficulty=Difficulty.HARD,
                room_name=f"Phòng {player_count} người",
            )
            for width, height in ((960, 640), (1280, 720)):
                with self.subTest(players=player_count, size=(width, height)):
                    view = RaceView(
                        self.root,
                        room_snapshot=snapshot,
                        race_id=f"race-{player_count}",
                        text_content=long_text,
                        char_count=len(long_text),
                        identity_id="s1",
                        font_family="Segoe UI",
                        on_leave=lambda: None,
                    )
                    view.pack(fill="both", expand=True)
                    self._render_at_size(width, height)
                    try:
                        self.assertGreaterEqual(view.typing_input.winfo_height(), 50)
                        self.assertGreater(view.finish_button.winfo_height(), 0)
                        self.assertLessEqual(view.canvas.winfo_height(), 160)
                        self.assertEqual(view.canvas.needs_scroll, player_count > 4)
                        btn_bottom = view.finish_button.winfo_rooty() + view.finish_button.winfo_height()
                        view_bottom = view.winfo_rooty() + view.winfo_height()
                        self.assertLessEqual(btn_bottom, view_bottom)
                    finally:
                        view.destroy()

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

    def test_ghost_race_canvas_and_result_mistakes_banner(self) -> None:
        self.addCleanup(lambda: set_active_theme("light"))
        canvas = RaceCanvas(
            self.root,
            members=(RoomMember("you", "Bạn", False), RoomMember("ghost", "Bóng ma (60 WPM)", False)),
            identity_id="you",
            font_family="TkDefaultFont",
            ghost_ids=("ghost",),
            compact=True,
        )
        self.addCleanup(canvas.destroy)
        canvas.update_players([
            RacePlayerProgress("you", "Bạn", 15, 75.0, ParticipantState.RACING),
            RacePlayerProgress("ghost", "Bóng ma (60 WPM)", 0, 100.0, ParticipantState.COMPLETED),
        ])
        set_active_theme("dark")
        canvas._redraw()
        items = canvas.find_all()
        self.assertTrue(items)
        texts = [canvas.itemcget(item_id, "text") for item_id in items if canvas.type(item_id) == "text"]
        self.assertIn("Bạn", texts)
        self.assertNotIn("Bạn (Bạn)", texts)
        self.assertEqual(canvas.itemcget(items[-1], "text"), "✓ Đích PB")

        result = RaceResultSnapshot(
            race_id="r-m",
            state=RaceState.FINISHED,
            results=(RaceResultItem("s1", "An", 1, 55.0, 95.0, 15000, ParticipantState.COMPLETED),),
        )
        res_view = ResultView(
            self.root,
            room_id="r1",
            room_name="Phòng",
            result=result,
            identity_id="s1",
            role=Role.PLAYER,
            is_host=True,
            font_family="TkDefaultFont",
            on_replay=lambda: None,
            on_leave=lambda: None,
            mistakes_text="'ế' (2), 'đ' (1)",
        )
        self.addCleanup(res_view.destroy)
        children_texts = [
            w.cget("text")
            for w in res_view.winfo_children()[1].winfo_children()[0].winfo_children()
            if isinstance(w, tk.Label)
        ]
        self.assertTrue(any("'ế' (2)" in txt for txt in children_texts))


if __name__ == "__main__":
    unittest.main()
