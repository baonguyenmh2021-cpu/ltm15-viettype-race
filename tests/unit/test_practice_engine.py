"""Unit tests for PracticeEngine, PracticeController, and PracticeView."""

import gc
import tkinter as tk
from types import SimpleNamespace
import unittest

from client.features.practice.controller import (
    PracticeController,
    PracticeError,
    PracticeFinishResult,
    PracticeHistoryEntry,
    PracticeHistoryPage,
    PracticeStarted,
)
from client.features.practice.view import PracticeView
from client.network.request_tracker import PendingRequest, RequestResult, RequestStatus
from common.commands import ClientCommand, ServerMessage
from common.enums import Difficulty, PracticeState, Role
from common.error_codes import ErrorCode
from common.protocol import DecodedMessage
from server.application.command_dispatcher import CommandRejected
from server.business.race.models import TextPassage
from server.business.race.practice_engine import (
    PracticeCountdownTickEffect,
    PracticeEngine,
    PracticeStartedEffect,
)


def _sample_passage() -> TextPassage:
    text = "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát."
    return TextPassage(
        text_version_id="tv-solo-1",
        difficulty=Difficulty.EASY,
        content=text,
        char_count=len(text),
        title="Mẫu luyện tập",
    )


class TestPracticeEngine(unittest.TestCase):
    def test_countdown_go_finish_and_score(self) -> None:
        engine = PracticeEngine(countdown_seconds=2, timeout_seconds=30.0)
        passage = _sample_passage()
        session = engine.start(
            session_id="s1",
            connection_id="c1",
            role=Role.PLAYER,
            account_id=42,
            text=passage,
        )
        self.assertEqual(session.state, PracticeState.COUNTDOWN)
        with self.assertRaises(CommandRejected) as active_err:
            engine.start(
                session_id="s1", connection_id="c1", role=Role.PLAYER, account_id=42, text=passage,
            )
        self.assertEqual(active_err.exception.code, ErrorCode.PRACTICE_ALREADY_ACTIVE)

        tick1 = engine.advance_countdown(session.practice_id, 1, now_ns=1_000_000_000)
        self.assertIsInstance(tick1, PracticeCountdownTickEffect)
        assert isinstance(tick1, PracticeCountdownTickEffect)
        self.assertEqual(tick1.seconds, 1)

        started = engine.advance_countdown(session.practice_id, 1, now_ns=2_000_000_000)
        self.assertIsInstance(started, PracticeStartedEffect)
        self.assertEqual(session.state, PracticeState.PRACTICING)

        effect = engine.finish(
            session_id="s1",
            practice_id=session.practice_id,
            typed_content=passage.content,
            received_at_ns=12_000_000_000,
        )
        self.assertEqual(effect.correct_chars, len(passage.content))
        self.assertEqual(effect.accuracy, 100.0)
        self.assertGreater(effect.wpm, 0.0)
        self.assertIsNone(engine.active_for_session("s1"))

        with self.assertRaises(CommandRejected) as dup_err:
            engine.finish(
                session_id="s1",
                practice_id=session.practice_id,
                typed_content=passage.content,
                received_at_ns=13_000_000_000,
            )
        self.assertEqual(dup_err.exception.code, ErrorCode.PRACTICE_ALREADY_FINISHED)

    def test_cancel_and_timeout(self) -> None:
        engine = PracticeEngine(countdown_seconds=1, timeout_seconds=5.0)
        passage = _sample_passage()

        s1 = engine.start(
            session_id="s1", connection_id="c1", role=Role.GUEST, account_id=None, text=passage,
        )
        cancelled = engine.cancel(session_id="s1", practice_id=s1.practice_id)
        self.assertEqual(cancelled.state, PracticeState.CANCELLED)
        self.assertIsNone(engine.active_for_session("s1"))

        s2 = engine.start(
            session_id="s1", connection_id="c1", role=Role.GUEST, account_id=None, text=passage,
        )
        engine.advance_countdown(s2.practice_id, 1, now_ns=1_000_000_000)
        timeout_effect = engine.handle_timeout(s2.practice_id, s2.generation)
        self.assertIsNotNone(timeout_effect)
        self.assertEqual(s2.state, PracticeState.EXPIRED)
        self.assertIsNone(engine.active_for_session("s1"))

    def test_word_aligned_finish_missing_extra_chars_and_rejects_extra_words(self) -> None:
        engine = PracticeEngine(countdown_seconds=1, timeout_seconds=30.0)
        text = "Tiếng Việt có dấu đẹp lắm mỗi ngày cùng nhau luyện gõ phím nhanh hơn."
        passage = TextPassage(
            text_version_id="tv-solo-align",
            difficulty=Difficulty.EASY,
            content=text,
            char_count=len(text),
            title="Neo theo từ",
        )
        session = engine.start(
            session_id="s1", connection_id="c1", role=Role.GUEST, account_id=None, text=passage,
        )
        engine.advance_countdown(session.practice_id, 1, now_ns=1_000_000_000)

        with self.assertRaises(CommandRejected) as extra_word_err:
            engine.finish(
                session_id="s1",
                practice_id=session.practice_id,
                typed_content=f"{text} dư",
                received_at_ns=5_000_000_000,
            )
        self.assertEqual(extra_word_err.exception.code, ErrorCode.INVALID_FINISH_LENGTH)

        typed = "Tieng  Viêệt có dấu đẹp lắm mỗi ngày cùng nhau luyện gõ phím nhanh hơn."
        effect = engine.finish(
            session_id="s1",
            practice_id=session.practice_id,
            typed_content=typed,
            received_at_ns=11_000_000_000,
        )
        expected_correct = len(text) - 1  # only missing 'ế'->'e' differs
        self.assertEqual(effect.correct_chars, expected_correct)
        self.assertEqual(effect.accuracy, round((100.0 * expected_correct) / len(typed), 2))
        self.assertEqual(effect.mistakes, (("ế", 1),))


class _FakeSession:
    def __init__(self, status: RequestStatus, *, data=None, code=None, extra_items=()) -> None:
        self.is_ready = True
        self.sent: list[tuple[ClientCommand, dict[str, object]]] = []
        self._status = status
        self._data = data
        self._code = code
        self._extra_items = extra_items
        self._last_request: PendingRequest | None = None

    def send_request(self, command: ClientCommand, payload: dict[str, object]) -> PendingRequest:
        self.sent.append((command, payload))
        self._last_request = PendingRequest("req-1", command, 0.0, 10.0)
        return self._last_request

    def poll(self) -> SimpleNamespace:
        assert self._last_request is not None
        response = SimpleNamespace(
            payload={"data": self._data} if self._data is not None else {},
            error_code=self._code,
        )
        result = RequestResult(
            request=self._last_request,
            status=self._status,
            completed_at=0.1,
            response=response,  # type: ignore[arg-type]
        )
        items = (*self._extra_items, result)
        self._extra_items = ()
        return SimpleNamespace(disconnected=False, items=items)


class TestPracticeController(unittest.TestCase):
    def test_start_captures_practice_events_and_parses_history(self) -> None:
        text_event = DecodedMessage(
            ServerMessage.PRACTICE_TEXT,
            {
                "practice_id": "p-1",
                "text_version_id": "tv-1",
                "title": "Đoạn 1",
                "difficulty": "EASY",
                "content": "abc",
                "char_count": 3,
            },
        )
        session = _FakeSession(
            RequestStatus.OK,
            data={"practice_id": "p-1", "difficulty": "EASY", "state": "COUNTDOWN"},
            extra_items=(text_event,),
        )
        controller = PracticeController(session)  # type: ignore[arg-type]
        started = controller.start(Difficulty.EASY)
        self.assertEqual(started.practice_id, "p-1")
        events = controller.poll_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].command, ServerMessage.PRACTICE_TEXT)

        hist_session = _FakeSession(
            RequestStatus.OK,
            data={
                "page": 1,
                "page_size": 20,
                "total": 1,
                "entries": [{
                    "practice_id": "p-1",
                    "title": "Đoạn 1",
                    "difficulty": "EASY",
                    "total_chars": 3,
                    "correct_chars": 3,
                    "wpm": 60.0,
                    "accuracy": 100.0,
                    "duration_ms": 600,
                    "started_at": "2026-12-06T12:00:00Z",
                    "finished_at": "2026-12-06T12:00:01Z",
                }],
            },
        )
        page = PracticeController(hist_session).get_history()  # type: ignore[arg-type]
        self.assertEqual(page.total, 1)
        self.assertEqual(page.entries[0].wpm, 60.0)

        err_session = _FakeSession(RequestStatus.ERR, code=ErrorCode.FORBIDDEN)
        with self.assertRaises(PracticeError) as err_ctx:
            PracticeController(err_session).get_history()  # type: ignore[arg-type]
        self.assertEqual(err_ctx.exception.code, ErrorCode.FORBIDDEN)


class _StubPracticeController:
    def __init__(self) -> None:
        self.events: list[DecodedMessage] = []
        self.finished_calls: list[tuple[str, str]] = []
        self.start_calls: list[tuple[Difficulty, bool]] = []

    def start(self, difficulty: Difficulty, *, with_ghost: bool = True) -> PracticeStarted:
        self.start_calls.append((difficulty, with_ghost))
        return PracticeStarted("p-1", difficulty, "COUNTDOWN")

    def finish(self, practice_id: str, content: str) -> PracticeFinishResult:
        self.finished_calls.append((practice_id, content))
        mistakes = (("ế", 1),) if "Tieng" in content else ()
        return PracticeFinishResult(practice_id, "COMPLETED", 72.0, 95.0, 17, 18, 833, True, mistakes)

    def cancel(self, _practice_id: str) -> None:
        return None

    def get_history(self, *, page: int = 1, page_size: int = 20) -> PracticeHistoryPage:
        return PracticeHistoryPage(
            page=page,
            page_size=page_size,
            total=1,
            entries=(
                PracticeHistoryEntry(
                    "p-1", "Mẫu", Difficulty.EASY, 5, 5, 72.0, 100.0, 833,
                    "2026-12-06T12:00:00Z", "2026-12-06T12:00:01Z",
                ),
            ),
        )

    def poll_events(self) -> tuple[DecodedMessage, ...]:
        out = tuple(self.events)
        self.events.clear()
        return out

    def clear_events(self) -> None:
        self.events.clear()


class TestPracticeView(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tkinter display unavailable: {exc}")

    def tearDown(self) -> None:
        if hasattr(self, "root"):
            self.root.destroy()
            del self.root
            gc.collect()

    def test_practice_view_lifecycle_and_history_for_player(self) -> None:
        stub = _StubPracticeController()
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())
        active_states: list[bool] = []
        view = PracticeView(
            self.root,
            stub,  # type: ignore[arg-type]
            role=Role.PLAYER,
            font_family="Segoe UI",
            submit=sync_submit,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
            on_active_changed=active_states.append,
        )
        view.refresh()
        self.assertEqual(len(view.history_table.get_children()), 1)

        view.start_button.invoke()
        self.assertTrue(view.is_active)
        self.assertEqual(active_states[-1], True)

        view.handle_event(DecodedMessage(
            ServerMessage.PRACTICE_TEXT,
            {
                "practice_id": "p-1",
                "text_version_id": "tv-1",
                "title": "Mẫu",
                "difficulty": "EASY",
                "content": "abcde",
                "char_count": 5,
            },
        ))
        view.handle_event(DecodedMessage(
            ServerMessage.PRACTICE_GO,
            {"practice_id": "p-1", "time_limit": 180},
        ))
        self.assertEqual(str(view.typing_input.cget("state")), "normal")
        view.typing_input.insert("1.0", "abcde")
        view._evaluate_input()
        self.assertEqual(str(view.finish_button.cget("state")), "normal")

        view.finish_button.invoke()
        self.assertEqual(stub.finished_calls, [("p-1", "abcde")])
        self.assertFalse(view.is_active)
        self.assertEqual(active_states[-1], False)
        self.assertIn("72.00 WPM", view.status_banner.get())

    def test_practice_view_word_aligned_extra_char_without_error_banner(self) -> None:
        stub = _StubPracticeController()
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())
        view = PracticeView(
            self.root,
            stub,  # type: ignore[arg-type]
            role=Role.PLAYER,
            font_family="Segoe UI",
            submit=sync_submit,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
        )
        view.start_button.invoke()
        view.handle_event(DecodedMessage(
            ServerMessage.PRACTICE_TEXT,
            {
                "practice_id": "p-1",
                "text_version_id": "tv-1",
                "title": "Mẫu",
                "difficulty": "EASY",
                "content": "Tiếng Việt đẹp lắm",
                "char_count": 18,
            },
        ))
        view.handle_event(DecodedMessage(
            ServerMessage.PRACTICE_GO,
            {"practice_id": "p-1", "time_limit": 180},
        ))
        typed = "Tiếngg  Việt đẹp lắm"
        view.typing_input.insert("1.0", typed)
        view._evaluate_input()
        self.assertEqual(str(view.finish_button.cget("state")), "normal")
        self.assertEqual(view.message.get(), "")

        view.typing_input.insert("end", " thêm")
        view._evaluate_input()
        self.assertEqual(str(view.finish_button.cget("state")), "disabled")
        self.assertIn("dư 1 từ", view.message.get())

    def test_practice_view_ghost_lane_and_weak_keys_accumulation(self) -> None:
        stub = _StubPracticeController()
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())
        view = PracticeView(
            self.root,
            stub,  # type: ignore[arg-type]
            role=Role.GUEST,
            font_family="Segoe UI",
            submit=sync_submit,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
        )
        view.start_button.invoke()
        self.assertEqual(stub.start_calls[-1], (Difficulty.EASY, True))

        view.handle_event(DecodedMessage(
            ServerMessage.PRACTICE_TEXT,
            {
                "practice_id": "p-1",
                "text_version_id": "tv-1",
                "title": "Mẫu",
                "difficulty": "EASY",
                "content": "Tiếng Việt đẹp lắm",
                "char_count": 18,
                "ghost": {
                    "name": "Bóng ma (Khach)",
                    "wpm": 60.0,
                    "accuracy": 100.0,
                    "correct_chars": 18,
                    "duration_ms": 3600,
                },
            },
        ))
        self.assertIn("60.0 WPM", view.ghost_status_var.get())
        view.handle_event(DecodedMessage(
            ServerMessage.PRACTICE_GO,
            {"practice_id": "p-1", "time_limit": 180},
        ))
        view.typing_input.insert("1.0", "Tieng Việt đẹp lắm")
        view._evaluate_input()
        view.pack(fill="both", expand=True)
        self.root.geometry("960x640")
        self.root.update_idletasks()
        self.assertGreater(view.ghost_canvas.winfo_reqheight(), 60)
        self.assertGreater(view.typing_input.winfo_reqheight(), 30)
        self.assertLessEqual(view.winfo_reqheight(), 640)
        view.finish_button.invoke()
        self.assertIn("'ế' (1)", view.weak_keys_var.get())
        self.assertIn("Vượt bóng ma", view.hint_var.get())

        view.ghost_enabled_var.set(False)
        view._on_ghost_toggled()
        self.assertIn("Đang tắt", view.ghost_status_var.get())
        view.start_button.invoke()
        self.assertEqual(stub.start_calls[-1], (Difficulty.EASY, False))

    def test_practice_view_preserves_typing_input_and_finish_on_compact_window(self) -> None:
        stub = _StubPracticeController()
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())
        player_view = PracticeView(
            self.root,
            stub,  # type: ignore[arg-type]
            role=Role.PLAYER,
            font_family="Segoe UI",
            submit=sync_submit,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
        )
        player_view.pack(fill="both", expand=True, padx=28, pady=22)
        try:
            self.root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        try:
            for width, height in ((960, 640), (1280, 720)):
                with self.subTest(size=(width, height)):
                    self.root.geometry(f"{width}x{height}")
                    self.root.deiconify()
                    self.root.update_idletasks()
                    self.root.update()
                    self.assertGreaterEqual(player_view.typing_input.winfo_height(), 50)
                    self.assertGreater(player_view.finish_button.winfo_height(), 0)
                    btn_bottom = player_view.finish_button.winfo_rooty() + player_view.finish_button.winfo_height()
                    view_bottom = player_view.winfo_rooty() + player_view.winfo_height()
                    self.assertLessEqual(btn_bottom, view_bottom)
        finally:
            self.root.withdraw()
            player_view.destroy()


if __name__ == "__main__":
    unittest.main()
