"""Unit tests for ChatController, OnlineChatView, and RoomView room chat."""

import gc
import tkinter as tk
from types import SimpleNamespace
import unittest

from client.features.chat.controller import (
    ChatController,
    ChatError,
    GlobalChatMessage,
    OnlineUser,
    PrivateChatMessage,
)
from client.features.chat.online_view import OnlineChatView
from client.features.room.view import RoomView
from client.network.request_tracker import PendingRequest, RequestResult, RequestStatus
from common.commands import ClientCommand, ServerMessage
from common.constants import MAX_CHAT_LENGTH
from common.enums import ActivityState, Difficulty, Role, RoomState
from common.error_codes import ErrorCode
from common.models import RoomMember, RoomSnapshot
from common.protocol import DecodedMessage


class _FakeChatSession:
    def __init__(self, status: RequestStatus, *, data=None, code=None) -> None:
        self.is_ready = True
        self.sent: list[tuple[ClientCommand, dict[str, object]]] = []
        self._status = status
        self._data = data
        self._code = code
        self._observer = None
        self._last_request: PendingRequest | None = None

    def set_event_observer(self, observer) -> None:
        self._observer = observer

    def emit_event(self, message: DecodedMessage) -> None:
        if self._observer is not None:
            self._observer(message)

    def send_request(self, command: ClientCommand, payload: dict[str, object]) -> PendingRequest:
        self.sent.append((command, payload))
        self._last_request = PendingRequest("req-1", command, 0.0, 10.0)
        return self._last_request

    def poll(self) -> SimpleNamespace:
        if self._last_request is None:
            return SimpleNamespace(disconnected=False, items=())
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
        self._last_request = None
        return SimpleNamespace(disconnected=False, items=(result,))


class TestChatController(unittest.TestCase):
    def test_list_online_and_chat_validation_and_events(self) -> None:
        session = _FakeChatSession(
            RequestStatus.OK,
            data={"users": [{"id": "s1", "name": "An", "role": "PLAYER", "activity": "LOBBY"}]},
        )
        controller = ChatController(session)  # type: ignore[arg-type]
        users = controller.list_online()
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0].name, "An")
        self.assertEqual(users[0].activity, ActivityState.LOBBY)

        with self.assertRaises(ChatError) as empty_err:
            controller.send_room_chat("r1", "   ")
        self.assertEqual(empty_err.exception.code, ErrorCode.EMPTY_MESSAGE)

        with self.assertRaises(ChatError) as long_err:
            controller.send_private_chat("s2", "a" * (MAX_CHAT_LENGTH + 1))
        self.assertEqual(long_err.exception.code, ErrorCode.CHAT_TOO_LONG)

        event = DecodedMessage(
            ServerMessage.CHAT_MESSAGE,
            {
                "room_id": "r1",
                "sender_id": "s2",
                "sender_name": "Bình",
                "content": "Chào bạn",
                "sent_at": "2026-12-06T17:00:00Z",
            },
        )
        session.emit_event(event)
        polled = controller.poll_events()
        self.assertEqual(polled, (event,))

        with self.assertRaises(ChatError) as empty_global:
            controller.send_global_chat("   ")
        self.assertEqual(empty_global.exception.code, ErrorCode.EMPTY_MESSAGE)

        global_session = _FakeChatSession(
            RequestStatus.OK,
            data={
                "sender_id": "s1",
                "sender_name": "An",
                "content": "Chào mọi người",
                "sent_at": "2026-12-06T17:05:00Z",
            },
        )
        sent_global = ChatController(global_session).send_global_chat("  Chào mọi người  ")  # type: ignore[arg-type]
        self.assertEqual(sent_global.content, "Chào mọi người")
        self.assertEqual(global_session.sent, [(ClientCommand.CHAT_GLOBAL, {"content": "Chào mọi người"})])


class _StubChatController:
    def __init__(self) -> None:
        self.sent_private: list[tuple[str, str]] = []
        self.sent_global: list[str] = []

    def list_online(self) -> tuple[OnlineUser, ...]:
        return (
            OnlineUser("s1", "An", Role.PLAYER, ActivityState.LOBBY),
            OnlineUser("s2", "Bình", Role.GUEST, ActivityState.IN_ROOM),
        )

    def send_private_chat(self, recipient_id: str, content: str) -> PrivateChatMessage:
        self.sent_private.append((recipient_id, content))
        return PrivateChatMessage("s1", "Bạn", recipient_id, content, "2026-12-06T17:00:00Z")

    def send_global_chat(self, content: str) -> GlobalChatMessage:
        self.sent_global.append(content)
        return GlobalChatMessage("s1", "Bạn", content, "2026-12-06T17:00:00Z")


class TestChatViews(unittest.TestCase):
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

    def test_online_chat_view_refresh_select_send_and_receive(self) -> None:
        stub = _StubChatController()
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())
        view = OnlineChatView(
            self.root,
            stub,  # type: ignore[arg-type]
            identity_id="s1",
            font_family="Segoe UI",
            submit=sync_submit,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
        )
        view.refresh()
        self.assertEqual(len(view.user_table.get_children()), 2)

        # Global Chat is active by default and ready to send immediately.
        self.assertIn("Kênh chat chung", view.peer_header_var.get())
        self.assertEqual(str(view.chat_entry.cget("state")), "normal")
        view.draft_var.set("Alo cả nhà!")
        view.send_button.invoke()
        self.assertEqual(stub.sent_global, ["Alo cả nhà!"])
        self.assertIn("Alo cả nhà!", view.chat_log.get("1.0", "end"))

        # DM received while on Global Chat adds unread badge without hijacking channel.
        view.receive_private_message(
            PrivateChatMessage("s2", "Bình", "s1", "Nhắn trước nè", "2026-12-06T17:00:30Z"),
        )
        self.assertIn("Kênh chat chung", view.peer_header_var.get())
        self.assertIn("(1 mới)", view.user_table.item("s2", "values")[0])

        # Selecting peer switches to DM and clears unread indicator.
        view.user_table.selection_set("s2")
        view._on_peer_selected(None)  # type: ignore[arg-type]
        self.assertEqual(view.user_table.item("s2", "values")[0], "Bình")
        self.assertIn("Nhắn trước nè", view.chat_log.get("1.0", "end"))
        view.draft_var.set("Xin chào Bình")
        view._send_private()
        self.assertEqual(stub.sent_private, [("s2", "Xin chào Bình")])
        self.assertEqual(view.draft_var.get(), "")
        self.assertIn("Xin chào Bình", view.chat_log.get("1.0", "end"))

        view.receive_private_message(
            PrivateChatMessage("s2", "Bình", "s1", "Chào lại nhé", "2026-12-06T17:01:00Z"),
        )
        self.assertIn("Chào lại nhé", view.chat_log.get("1.0", "end"))

        # Receiving a global message while in DM marks global unread; clicking global switches back.
        view.receive_global_message(
            GlobalChatMessage("s2", "Bình", "Vào phòng 1 nhé", "2026-12-06T17:02:00Z"),
        )
        self.assertIn("1 mới", view.global_channel_button.cget("text"))
        view.global_channel_button.invoke()
        self.assertIn("Kênh chat chung", view.peer_header_var.get())
        self.assertNotIn("mới", view.global_channel_button.cget("text"))
        self.assertIn("Vào phòng 1 nhé", view.chat_log.get("1.0", "end"))

    def test_room_view_chat_append_and_submit(self) -> None:
        sent_room_chat: list[str] = []
        snapshot = RoomSnapshot(
            room_id="r1",
            state=RoomState.WAITING,
            members=(RoomMember("s1", "An", False), RoomMember("s2", "Bình", False)),
            host_id="s1",
            capacity=4,
            difficulty=Difficulty.EASY,
            room_name="Phòng 1",
        )
        room = RoomView(
            self.root,
            snapshot,
            identity_id="s1",
            font_family="Segoe UI",
            on_leave=lambda: None,
            on_chat=sent_room_chat.append,
        )
        room.chat_draft.set("Sẵn sàng chưa?")
        room.chat_send_button.invoke()
        self.assertEqual(sent_room_chat, ["Sẵn sàng chưa?"])
        self.assertEqual(room.chat_draft.get(), "")

        room.append_chat("Bình", "Rồi nha", "2026-12-06T17:02:00Z", is_self=False)
        self.assertIn("Bình: Rồi nha", room.chat_log.get("1.0", "end"))


if __name__ == "__main__":
    unittest.main()
