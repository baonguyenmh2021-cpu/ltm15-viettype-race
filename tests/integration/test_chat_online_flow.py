"""Integration tests for LIST_ONLINE, ONLINE_UPDATE, CHAT_ROOM, and CHAT_PRIVATE."""

import threading
import time
import unittest
from queue import Queue
from unittest.mock import patch

from client.features.auth.controller import AuthController
from client.features.chat.controller import ChatController, ChatError, parse_online_users
from client.features.lobby.controller import LobbyController
from client.network.client_session import ClientSession
from common.commands import ServerMessage
from common.enums import ActivityState, Difficulty, Role, RoomType
from common.error_codes import ErrorCode
from server.config import ServerConfig
from server.runtime import ServerRuntime
from tests.integration.test_ranking_flow import _InMemoryAccountRepo, _StubRaceRepo


def _wait_chat_event(controller: ChatController, command: ServerMessage, *, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for ev in controller.poll_events():
            if ev.command is command:
                return ev
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {command.value}")


class TestChatAndOnlineFlow(unittest.TestCase):
    def _start_server(self) -> ServerRuntime:
        runtimes: Queue[ServerRuntime | BaseException] = Queue(maxsize=1)
        accounts = _InMemoryAccountRepo()

        def supervise() -> None:
            try:
                config = ServerConfig("127.0.0.1", 0, 8, enable_guest=True, postgres_accounts=True)
                with patch("server.runtime.AccountRepository", return_value=accounts):
                    runtime = ServerRuntime(config, race_repository=_StubRaceRepo())
            except BaseException as exc:
                runtimes.put(exc)
                return
            runtimes.put(runtime)
            runtime.run()

        supervisor = threading.Thread(target=supervise, daemon=True)
        supervisor.start()
        item = runtimes.get(timeout=10)
        if isinstance(item, BaseException):
            raise item
        runtime = item

        def cleanup() -> None:
            runtime.request_shutdown()
            supervisor.join(12)
            self.assertFalse(supervisor.is_alive())

        self.addCleanup(cleanup)
        self.assertTrue(runtime.ready.wait(5))
        return runtime

    def test_online_list_room_chat_and_private_chat(self) -> None:
        runtime = self._start_server()
        host, port = runtime.network.server.bound_address

        s1 = ClientSession(host, port)
        s1.connect()
        self.addCleanup(s1.close)
        auth1 = AuthController(s1)
        auth1.register("my_user", "Trà My", "MatKhauManh123!")
        id1 = auth1.login("my_user", "MatKhauManh123!")
        chat1 = ChatController(s1)
        lobby1 = LobbyController(s1)

        s2 = ClientSession(host, port)
        s2.connect()
        self.addCleanup(s2.close)
        id2 = AuthController(s2).enter_guest("KhachMy")
        chat2 = ChatController(s2)
        lobby2 = LobbyController(s2)

        # 1. LIST_ONLINE returns both active participants.
        users = chat1.list_online()
        by_id = {u.session_id: u for u in users}
        self.assertEqual(set(by_id), {id1.session_id, id2.session_id})
        self.assertEqual(by_id[id1.session_id].activity, ActivityState.LOBBY)
        self.assertEqual(by_id[id2.session_id].role, Role.GUEST)

        # 2. Creating a room pushes ONLINE_UPDATE showing IN_ROOM to peer.
        chat2.poll_events()
        room = lobby1.create_room(
            name="Phòng Chat", capacity=4, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        online_ev = _wait_chat_event(chat2, ServerMessage.ONLINE_UPDATE)
        pushed_users = {u.session_id: u for u in parse_online_users(online_ev.payload)}
        self.assertEqual(pushed_users[id1.session_id].activity, ActivityState.IN_ROOM)

        # 3. Joining room and chatting inside room delivers CHAT_MESSAGE to both.
        lobby2.join_room(room.room_id, None)
        chat1.send_room_chat(room.room_id, "Chào cả phòng!")
        ev1 = _wait_chat_event(chat1, ServerMessage.CHAT_MESSAGE)
        ev2 = _wait_chat_event(chat2, ServerMessage.CHAT_MESSAGE)
        self.assertEqual(ev1.payload["content"], "Chào cả phòng!")
        self.assertEqual(ev2.payload["sender_name"], "Trà My")

        # 4. Private chat works even while LobbyController.poll_room() also polls session.
        chat1.send_private_chat(id2.session_id, "Nhắn riêng nè")
        lobby2.poll_room(room.room_id)
        priv_ev = _wait_chat_event(chat2, ServerMessage.PRIVATE_MESSAGE)
        self.assertEqual(priv_ev.payload["sender_id"], id1.session_id)
        self.assertEqual(priv_ev.payload["content"], "Nhắn riêng nè")

        # 5. Global chat broadcasts to all active participants (including guest & lobby).
        lobby2.leave_room(room.room_id)
        sent_global = chat1.send_global_chat("Mọi người ơi vào đua nè!")
        self.assertEqual(sent_global.content, "Mọi người ơi vào đua nè!")
        glob_ev2 = _wait_chat_event(chat2, ServerMessage.GLOBAL_MESSAGE)
        self.assertEqual(glob_ev2.payload["sender_id"], id1.session_id)
        self.assertEqual(glob_ev2.payload["sender_name"], "Trà My")
        self.assertEqual(glob_ev2.payload["content"], "Mọi người ơi vào đua nè!")

        # 6. Once guest logs out, private chat rejects with RECIPIENT_OFFLINE.
        AuthController(s2).logout()
        _wait_chat_event(chat1, ServerMessage.ONLINE_UPDATE)
        with self.assertRaises(ChatError) as offline_err:
            chat1.send_private_chat(id2.session_id, "Còn đó không?")
        self.assertEqual(offline_err.exception.code, ErrorCode.RECIPIENT_OFFLINE)


if __name__ == "__main__":
    unittest.main()
