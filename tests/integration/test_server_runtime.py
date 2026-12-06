"""Loopback checks for the composed server and its lifecycle."""

import os
import socket
import threading
import time
import unittest
from hashlib import pbkdf2_hmac
from queue import Queue
from unittest.mock import patch
from uuid import uuid4

from client.features.auth.controller import AuthController, AuthError
from client.features.connection.controller import ConnectionController
from client.features.lobby.controller import LobbyController, LobbyError, RoomPage
from client.network.client_session import ClientSession
from client.network.udp_discovery import UDPDiscoveryClient
from common.commands import ClientCommand, ServerMessage
from common.constants import PROTOCOL_VERSION
from common.enums import Difficulty, Role, RoomState, RoomType
from common.error_codes import ErrorCode
from common.protocol import decode_message, encode_message
from server.config import ServerConfig
from server.business.auth.passwords import derive_password, verify_password
from server.runtime import ServerRuntime


class HeartbeatClock:
    def __init__(self):
        self._lock = threading.Lock()
        self._now_ns = 0

    def __call__(self):
        with self._lock:
            return self._now_ns

    def advance(self, seconds):
        with self._lock:
            self._now_ns += seconds * 1_000_000_000


class TestServerRuntime(unittest.TestCase):
    def start_runtime(self, *, enable_guest=False, account_db=None, **runtime_options):
        runtimes = Queue(maxsize=1)
        results = Queue(maxsize=1)

        def supervise():
            config = ServerConfig(
                "127.0.0.1", 0, 4, enable_guest=enable_guest,
                postgres_accounts=account_db is not None,
            )
            if account_db is None:
                runtime = ServerRuntime(config, **runtime_options)
            else:
                with patch.dict(os.environ, {"LTM15_POSTGRES_DSN": account_db}):
                    runtime = ServerRuntime(config, **runtime_options)
            runtimes.put(runtime)
            results.put((runtime.run(), runtime.lifecycle.report))

        supervisor = threading.Thread(target=supervise, daemon=True)
        supervisor.start()
        runtime = runtimes.get(timeout=5)

        def cleanup():
            runtime.request_shutdown()
            supervisor.join(12)
            self.assertFalse(supervisor.is_alive())

        self.addCleanup(cleanup)
        self.assertTrue(runtime.ready.wait(5))
        return runtime, results

    def test_graceful_shutdown_cleans_active_tcp_connection(self):
        runtime, results = self.start_runtime()
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                for request_id in ("first", "second"):
                    peer.sendall(encode_message(ClientCommand.HELLO, {
                        "req_id": request_id,
                        "version": PROTOCOL_VERSION,
                    }))
                    frame = reader.readline()
                    self.assertTrue(frame.endswith(b"\n"))
                    response = decode_message(frame[:-1], from_client=False)
                    self.assertIs(response.command, ServerMessage.OK)
                    self.assertEqual(response.payload["req_id"], request_id)
                    self.assertEqual(response.payload["data"]["mode"], "NETWORK_SMOKE_TEST")

                runtime.request_shutdown()
                success, report = results.get(timeout=12)
                self.assertEqual(reader.read(1), b"")

        self.assertTrue(success, report)
        self.assertTrue(report.clean)
        self.assertEqual(report.shutdown_sequence, 4)
        self.assertTrue(report.producers_quiesced)
        self.assertFalse(report.coordinator_alive)
        self.assertEqual(report.pending_events, 0)
        self.assertEqual(runtime.network.server.manager.count, 0)

    def test_unexpected_listener_exit_fails_runtime(self):
        runtime, results = self.start_runtime()
        runtime.network.stop()
        success, report = results.get(timeout=12)
        self.assertFalse(success)
        self.assertTrue(report.producers_quiesced)
        self.assertEqual(report.pending_events, 0)
        self.assertFalse(report.coordinator_alive)

    def test_protocol_violation_suppresses_later_hello_on_same_socket(self):
        runtime, _ = self.start_runtime()
        frame = encode_message(ClientCommand.HELLO, {
            "req_id": "after-bad-frame",
            "version": PROTOCOL_VERSION,
        })
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            peer.sendall(b"HELLO|{\n" + frame)
            try:
                self.assertEqual(peer.recv(1), b"")
            except (ConnectionResetError, ConnectionAbortedError):
                pass

        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as healthy:
            healthy.sendall(frame)
            with healthy.makefile("rb") as reader:
                response = decode_message(reader.readline()[:-1], from_client=False)
            self.assertIs(response.command, ServerMessage.OK)

    def exchange(self, peer, reader, command, request_id, **payload):
        peer.sendall(encode_message(command, {"req_id": request_id, **payload}))
        return self.read_reply(reader, command, request_id)

    def read_reply(self, reader, command, request_id):
        result = self.read_message(reader)
        self.assertEqual(result.payload["req_id"], request_id)
        self.assertEqual(result.payload["cmd"], command.value)
        return result

    def read_message(self, reader):
        frame = reader.readline()
        self.assertTrue(frame.endswith(b"\n"))
        return decode_message(frame[:-1], from_client=False)

    def read_ping(self, reader):
        result = self.read_message(reader)
        self.assertIs(result.command, ServerMessage.PING)
        self.assertEqual(set(result.payload), {"ping_id"})
        self.assertTrue(result.payload["ping_id"])
        return result.payload["ping_id"]

    def assert_error(self, response, code):
        self.assertIs(response.command, ServerMessage.ERR)
        self.assertEqual(response.error_code, code)

    def test_guest_requires_hello_and_returns_identity(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "early", nickname="Nguyễn",
                ), ErrorCode.INVALID_STATE)
                hello = self.exchange(
                    peer, reader, ClientCommand.HELLO, "hello", version=PROTOCOL_VERSION,
                )
                self.assertIs(hello.command, ServerMessage.OK)
                self.assertEqual(hello.payload["data"], {
                    "version": PROTOCOL_VERSION, "server_name": "VietType Race",
                })
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.HELLO, "hello-again", version=PROTOCOL_VERSION,
                ), ErrorCode.INVALID_STATE)
                guest = self.exchange(
                    peer, reader, ClientCommand.GUEST, "guest", nickname="Nguyễn",
                )
                self.assertIs(guest.command, ServerMessage.OK)
                data = guest.payload["data"]
                self.assertEqual(set(data), {"session_id", "display_name", "role"})
                self.assertTrue(data["session_id"])
                self.assertEqual(data["display_name"], "Nguyễn")
                self.assertEqual(data["role"], "GUEST")
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "again", nickname="Khách khác",
                ), ErrorCode.INVALID_STATE)

    def test_version_mismatch_does_not_advance_guest_negotiation(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.HELLO, "old", version="999.0",
                ), ErrorCode.VERSION_MISMATCH)
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "early", nickname="Khách",
                ), ErrorCode.INVALID_STATE)
                hello = self.exchange(
                    peer, reader, ClientCommand.HELLO, "correct", version=PROTOCOL_VERSION,
                )
                self.assertIs(hello.command, ServerMessage.OK)

    def test_list_rooms_requires_session_and_returns_empty_page_for_guest(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.negotiate(peer, reader)
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LIST_ROOMS, "before-guest", page=1,
            ), ErrorCode.UNAUTHENTICATED)
            guest = self.exchange(peer, reader, ClientCommand.GUEST, "guest", nickname="Hằng")
            self.assertIs(guest.command, ServerMessage.OK)

            rooms = self.exchange(peer, reader, ClientCommand.LIST_ROOMS, "rooms", page=1)
            self.assertIs(rooms.command, ServerMessage.OK)
            self.assertEqual(rooms.payload["data"], {
                "page": 1, "page_size": 20, "total": 0, "rooms": [],
            })
            filtered = self.exchange(
                peer, reader, ClientCommand.LIST_ROOMS, "filtered",
                page=2, page_size=5, search="Đua", difficulty="EASY",
            )
            self.assertIs(filtered.command, ServerMessage.OK)
            self.assertEqual(filtered.payload["data"], {
                "page": 2, "page_size": 5, "total": 0, "rooms": [],
            })
            logout = self.exchange(peer, reader, ClientCommand.LOGOUT, "logout")
            self.assertIs(logout.command, ServerMessage.OK)
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LIST_ROOMS, "after-logout", page=1,
            ), ErrorCode.UNAUTHENTICATED)

    def test_guest_logout_requires_session_and_allows_reusing_tcp(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGOUT, "before-hello",
            ), ErrorCode.INVALID_STATE)
            self.negotiate(peer, reader)
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGOUT, "before-guest",
            ), ErrorCode.UNAUTHENTICATED)
            guest = self.exchange(peer, reader, ClientCommand.GUEST, "guest", nickname="Ánh")
            self.assertIs(guest.command, ServerMessage.OK)

            logout = self.exchange(peer, reader, ClientCommand.LOGOUT, "logout")
            self.assertIs(logout.command, ServerMessage.OK)
            self.assertEqual(logout.payload["data"], {})
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGOUT, "repeated-logout",
            ), ErrorCode.UNAUTHENTICATED)
            another = self.exchange(
                peer, reader, ClientCommand.GUEST, "new-guest", nickname="Ánh",
            )
            self.assertIs(another.command, ServerMessage.OK)
            self.assertNotEqual(guest.payload["data"]["session_id"],
                                another.payload["data"]["session_id"])

    def test_quit_before_hello_sends_ok_even_when_peer_finishes_writing(self):
        runtime, results = self.start_runtime(enable_guest=True)
        address = runtime.network.server.bound_address
        with patch.object(runtime.network.server, "_on_disconnected",
                          wraps=runtime.network.server._on_disconnected) as disconnected:
            with (
                socket.create_connection(address, timeout=5) as peer,
                peer.makefile("rb") as reader,
            ):
                peer.sendall(encode_message(ClientCommand.QUIT, {"req_id": "quit-first"}))
                peer.shutdown(socket.SHUT_WR)
                reply = self.read_reply(reader, ClientCommand.QUIT, "quit-first")
                self.assertIs(reply.command, ServerMessage.OK)
                self.assertEqual(reply.payload["data"], {})
                self.assertEqual(reader.read(1), b"")
            runtime.request_shutdown()
            success, report = results.get(timeout=12)
            self.assertTrue(success, report)
            disconnected.assert_called_once()
        self.assertEqual(runtime.network.server.manager.count, 0)

    def test_quit_preserves_earlier_replies_and_discards_later_commands(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        address = runtime.network.server.bound_address
        with (
            socket.create_connection(address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            peer.sendall(
                encode_message(ClientCommand.HELLO, {"req_id": "hello", "version": PROTOCOL_VERSION})
                + encode_message(ClientCommand.QUIT, {"req_id": "quit"})
                + encode_message(ClientCommand.GUEST, {"req_id": "too-late", "nickname": "Ánh"})
            )
            self.assertIs(self.read_reply(reader, ClientCommand.HELLO, "hello").command, ServerMessage.OK)
            self.assertIs(self.read_reply(reader, ClientCommand.QUIT, "quit").command, ServerMessage.OK)
            self.assertEqual(reader.read(1), b"")

    def test_heartbeat_starts_after_hello_and_expires_a_silent_guest(self):
        clock = HeartbeatClock()
        runtime, _ = self.start_runtime(enable_guest=True, clock_ns=clock)
        address = runtime.network.server.bound_address
        with socket.create_connection(address, timeout=5) as peer:
            clock.advance(30)
            peer.settimeout(0.15)
            with self.assertRaises(TimeoutError):
                peer.recv(1)
            peer.settimeout(5)
            with peer.makefile("rb") as reader:
                self.negotiate(peer, reader)
                original = self.exchange(peer, reader, ClientCommand.GUEST, "guest", nickname="Ánh")
                self.assertIs(original.command, ServerMessage.OK)
                clock.advance(10)
                first_ping = self.read_ping(reader)
                peer.sendall(encode_message(ClientCommand.PONG, {"ping_id": first_ping + "wrong"}))
                clock.advance(10)
                self.assertNotEqual(self.read_ping(reader), first_ping)
                clock.advance(10)
                self.assertEqual(reader.read(1), b"")

        with (
            socket.create_connection(address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.negotiate(peer, reader)
            replacement = self.exchange(peer, reader, ClientCommand.GUEST, "guest", nickname="Ánh")
            self.assertIs(replacement.command, ServerMessage.OK)
            self.assertNotEqual(replacement.payload["data"]["session_id"],
                                original.payload["data"]["session_id"])

    def test_valid_pong_survives_logout_and_cannot_refresh_twice(self):
        clock = HeartbeatClock()
        runtime, _ = self.start_runtime(enable_guest=True, clock_ns=clock)
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.negotiate(peer, reader)
            guest = self.exchange(peer, reader, ClientCommand.GUEST, "guest", nickname="Ánh")
            self.assertIs(guest.command, ServerMessage.OK)
            clock.advance(10)
            first_ping = self.read_ping(reader)
            logout = self.exchange(peer, reader, ClientCommand.LOGOUT, "logout")
            self.assertIs(logout.command, ServerMessage.OK)
            peer.sendall(encode_message(ClientCommand.PONG, {"ping_id": first_ping}))
            guest = self.exchange(peer, reader, ClientCommand.GUEST, "guest-again", nickname="Ánh")
            self.assertIs(guest.command, ServerMessage.OK)
            clock.advance(5)
            peer.sendall(encode_message(ClientCommand.PONG, {"ping_id": first_ping}))
            logout = self.exchange(peer, reader, ClientCommand.LOGOUT, "logout-again")
            self.assertIs(logout.command, ServerMessage.OK)
            clock.advance(5)
            second_ping = self.read_ping(reader)
            clock.advance(10)
            self.assertNotEqual(self.read_ping(reader), second_ping)
            clock.advance(10)
            self.assertEqual(reader.read(1), b"")

    def test_client_session_answers_ping_without_application_polling(self):
        clock = HeartbeatClock()
        pongs = Queue()
        original_pong = ServerRuntime._pong

        def record_pong(runtime, context):
            result = original_pong(runtime, context)
            pongs.put(context.payload.body["ping_id"])
            return result

        with patch.object(ServerRuntime, "_pong", record_pong):
            runtime, _ = self.start_runtime(enable_guest=True, clock_ns=clock)
            session = ClientSession(*runtime.network.server.bound_address)
            self.addCleanup(session.close)
            self.assertTrue(session.connect().succeeded)
            ids = set()
            for _ in range(4):
                clock.advance(10)
                ping_id = pongs.get(timeout=5)
                self.assertNotIn(ping_id, ids)
                ids.add(ping_id)
            self.assertTrue(session.is_ready)
            self.assertEqual(session.pending_count, 0)
            self.assertEqual(session.poll().items, ())

    def test_guest_nickname_is_unique_until_disconnect(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        address = runtime.network.server.bound_address
        with socket.create_connection(address, timeout=5) as second:
            with second.makefile("rb") as second_reader:
                reply = self.exchange(
                    second, second_reader, ClientCommand.HELLO, "second", version=PROTOCOL_VERSION,
                )
                self.assertIs(reply.command, ServerMessage.OK)
                with socket.create_connection(address, timeout=5) as first:
                    with first.makefile("rb") as first_reader:
                        reply = self.exchange(
                            first, first_reader, ClientCommand.HELLO, "first", version=PROTOCOL_VERSION,
                        )
                        self.assertIs(reply.command, ServerMessage.OK)
                        original = self.exchange(
                            first, first_reader, ClientCommand.GUEST, "guest", nickname="Ánh",
                        )
                        self.assertIs(original.command, ServerMessage.OK)
                        self.assert_error(self.exchange(
                            second, second_reader, ClientCommand.GUEST, "taken", nickname=" a\u0301nh ",
                        ), ErrorCode.NICKNAME_EXISTS)

                deadline = time.monotonic() + 5
                attempt = 0
                while time.monotonic() < deadline:
                    attempt += 1
                    reply = self.exchange(
                        second, second_reader, ClientCommand.GUEST, f"retry-{attempt}", nickname="Ánh",
                    )
                    if reply.command is ServerMessage.OK:
                        self.assertNotEqual(reply.payload["data"]["session_id"],
                                            original.payload["data"]["session_id"])
                        return
                    self.assert_error(reply, ErrorCode.NICKNAME_EXISTS)
                    time.sleep(0.02)
                self.fail("Nickname was not released after the first connection closed.")

    def account_db(self):
        dsn = os.environ.get("LTM15_TEST_POSTGRES_DSN")
        if not dsn:
            self.skipTest("Set LTM15_TEST_POSTGRES_DSN to a PostgreSQL test database.")
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        schema_name = f"ltm15_test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

        def drop_schema():
            with psycopg.connect(dsn) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

        self.addCleanup(drop_schema)
        return make_conninfo(dsn, options=f"-c search_path={schema_name}")

    def negotiate(self, peer, reader):
        response = self.exchange(
            peer, reader, ClientCommand.HELLO, "hello", version=PROTOCOL_VERSION,
        )
        self.assertIs(response.command, ServerMessage.OK)

    def open_auth_controller(self, runtime):
        connection = ConnectionController(UDPDiscoveryClient(8012))
        host, port = runtime.network.server.bound_address
        self.addCleanup(connection.disconnect)
        connection.connect(host, str(port))
        return connection, AuthController(connection.session)

    def test_desktop_guest_logout_releases_nickname_and_preserves_tcp(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        connection, auth = self.open_auth_controller(runtime)
        _, other_auth = self.open_auth_controller(runtime)
        original = auth.enter_guest("Khách thử")
        self.assertEqual((original.display_name, original.role), ("Khách thử", Role.GUEST))
        self.assertIsNone(original.player_id)
        lobby = LobbyController(connection.session)
        self.assertEqual(lobby.list_rooms(), RoomPage(1, 20, 0, ()))
        with self.assertRaisesRegex(AuthError, "VTRP 105"):
            other_auth.enter_guest("Khách thử")
        auth.logout()
        self.assertTrue(connection.is_connected)
        with self.assertRaisesRegex(LobbyError, "VTRP 101"):
            lobby.list_rooms()
        next_guest = other_auth.enter_guest("Khách thử")
        self.assertNotEqual(original.session_id, next_guest.session_id)

    def test_create_public_room_get_snapshot_and_leave_on_same_tcp(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.negotiate(peer, reader)
            fields = {"room_name": "Đua công khai", "capacity": 2,
                      "room_type": "PUBLIC", "difficulty": "EASY"}
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.CREATE, "create-before-auth", **fields,
            ), ErrorCode.UNAUTHENTICATED)
            identity = self.exchange(peer, reader, ClientCommand.GUEST, "guest", nickname="Hằng").payload["data"]
            created = self.exchange(peer, reader, ClientCommand.CREATE, "create", **fields)
            self.assertEqual(created.command, ServerMessage.OK)
            room = created.payload["data"]
            self.assertEqual(room["host_id"], identity["session_id"])
            self.assertEqual(room["members"], [{"id": identity["session_id"], "name": "Hằng", "ready": False}])
            room_id = room["room_id"]
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.CREATE, "create-again", **fields,
            ), ErrorCode.INVALID_STATE)
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.GET_ROOM, "other-room", room_id="other",
            ), ErrorCode.NOT_IN_ROOM)
            snapshot = self.exchange(peer, reader, ClientCommand.GET_ROOM, "get", room_id=room_id)
            self.assertEqual(snapshot.payload["data"], room)
            left = self.exchange(peer, reader, ClientCommand.LEAVE, "leave", room_id=room_id)
            self.assertEqual(left.command, ServerMessage.OK)
            listed = self.exchange(peer, reader, ClientCommand.LIST_ROOMS, "list", page=1)
            self.assertEqual(listed.payload["data"]["rooms"], [])
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.JOIN, "join-closed", room_id=room_id,
            ), ErrorCode.ROOM_NOT_FOUND)

    def test_private_room_join_updates_members_and_transfers_host_on_disconnect(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        host_connection, host_auth = self.open_auth_controller(runtime)
        guest_connection, guest_auth = self.open_auth_controller(runtime)
        observer_connection, observer_auth = self.open_auth_controller(runtime)
        host_auth.enter_guest("Chủ phòng")
        guest_identity = guest_auth.enter_guest("Khách tham gia")
        observer_auth.enter_guest("Người xem")
        host = LobbyController(host_connection.session)
        guest = LobbyController(guest_connection.session)
        observer = LobbyController(observer_connection.session)
        password = "  khóa phòng  "
        room = host.create_room(name="Phòng riêng", capacity=2, room_type=RoomType.PRIVATE,
                                difficulty=Difficulty.HARD, password=password)
        self.assertEqual((room.state, len(room.members)), (RoomState.WAITING, 1))
        self.assertEqual(observer.list_rooms().rooms[0].room_type, RoomType.PRIVATE)
        with self.assertRaisesRegex(LobbyError, "VTRP 203"):
            guest.join_room(room.room_id, password.strip())
        joined = guest.join_room(room.room_id, password)
        self.assertEqual([member.name for member in joined.members], ["Chủ phòng", "Khách tham gia"])
        self.assertEqual(self.wait_for_room_update(host, room.room_id), joined)
        with self.assertRaisesRegex(LobbyError, "VTRP 202"):
            observer.join_room(room.room_id, password)
        self.assertIsNone(observer.poll_room(room.room_id))
        self.assertEqual(self.wait_for_room_update(guest, room.room_id), joined)

        host_connection.session.close()
        updated = self.wait_for_room_update(guest, room.room_id)
        self.assertEqual(updated.host_id, guest_identity.session_id)
        self.assertEqual([member.id for member in updated.members], [guest_identity.session_id])
        guest.leave_room(room.room_id)
        self.assertTrue(guest_connection.is_connected)
        self.assertEqual(observer.list_rooms().total, 0)

    def test_ready_unready_and_host_difficulty_broadcast_room_updates(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        host_connection, host_auth = self.open_auth_controller(runtime)
        guest_connection, guest_auth = self.open_auth_controller(runtime)
        host_auth.enter_guest("Chủ phòng")
        guest_identity = guest_auth.enter_guest("Khách")
        host = LobbyController(host_connection.session)
        guest = LobbyController(guest_connection.session)
        room = host.create_room(name="Phòng sẵn sàng", capacity=3, room_type=RoomType.PUBLIC,
                                difficulty=Difficulty.EASY, password=None)
        guest.join_room(room.room_id, None)
        self.wait_for_room_update(host, room.room_id)
        self.wait_for_room_update(guest, room.room_id)

        self.assertIs(guest.set_ready(room.room_id, True), True)
        for watcher in (host, guest):
            update = self.wait_for_room_update(watcher, room.room_id)
            self.assertEqual({m.id: m.ready for m in update.members},
                             {room.host_id: False, guest_identity.session_id: True})
        self.assertIs(guest.set_ready(room.room_id, False), False)
        self.assertFalse(self.wait_for_room_update(host, room.room_id).members[1].ready)
        self.wait_for_room_update(guest, room.room_id)

        with self.assertRaisesRegex(LobbyError, "VTRP 206"):
            guest.set_difficulty(room.room_id, Difficulty.HARD)
        host.set_ready(room.room_id, True)
        self.wait_for_room_update(host, room.room_id)
        self.wait_for_room_update(guest, room.room_id)
        changed = host.set_difficulty(room.room_id, Difficulty.HARD)
        self.assertEqual(changed.difficulty, Difficulty.HARD)
        self.assertFalse(any(member.ready for member in changed.members))
        self.assertEqual(self.wait_for_room_update(guest, room.room_id), changed)

    def wait_for_room_update(self, lobby, room_id):
        until = time.monotonic() + 3
        while time.monotonic() < until:
            update = lobby.poll_room(room_id)
            if update is not None:
                return update
            time.sleep(0.01)
        self.fail("No ROOM_UPDATE arrived")

    def test_desktop_registration_login_and_errors_on_the_same_session(self):
        runtime, _ = self.start_runtime(account_db=self.account_db())
        connection, auth = self.open_auth_controller(runtime)
        password = " Mật khẩu demo ! "
        player_id = auth.register("ui_player", "Người chơi UI", password)
        with self.assertRaisesRegex(AuthError, "VTRP 104"):
            auth.register("ui_player", "Người chơi UI", password)
        with self.assertRaisesRegex(AuthError, "VTRP 103"):
            auth.login("ui_player", password.strip())
        identity = auth.login("ui_player", password)
        self.assertEqual((identity.player_id, identity.display_name, identity.role),
                         (player_id, "Người chơi UI", Role.PLAYER))
        self.assertEqual(LobbyController(connection.session).list_rooms(), RoomPage(1, 20, 0, ()))
        auth.logout()
        self.assertTrue(connection.is_connected)
        self.assertNotEqual(auth.login("ui_player", password).session_id, identity.session_id)

    def test_desktop_auth_timeout_closes_connection_to_avoid_late_session_changes(self):
        runtime, _ = self.start_runtime(account_db=self.account_db())
        connection, auth = self.open_auth_controller(runtime)
        entered, release = threading.Event(), threading.Event()

        def wait_for_release(_):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release account lookup.")
            return None

        with (
            patch.object(runtime._accounts, "find_credentials", side_effect=wait_for_release),
            patch("client.features.auth.controller.AUTH_TIMEOUT_SECONDS", 0.25),
        ):
            try:
                with self.assertRaisesRegex(ConnectionError, "chưa phản hồi"):
                    auth.login("ui_player", "Mật khẩu demo !")
                self.assertTrue(entered.is_set())
                self.assertFalse(connection.is_connected)
            finally:
                release.set()

    def test_register_stores_only_derived_password_and_keeps_connection(self):
        database = self.account_db()
        import psycopg

        runtime, _ = self.start_runtime(account_db=database)
        password = "Unique demo password 15!"
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.REGISTER, "before-hello",
                    username="Lan", password=password, display_name="Lan",
                ), ErrorCode.INVALID_STATE)
                self.negotiate(peer, reader)

                player_ids = []
                for username in ("Lan", "Linh"):
                    response = self.exchange(
                        peer, reader, ClientCommand.REGISTER, f"create-{username}",
                        username=username, password=password, display_name=username,
                    )
                    self.assertIs(response.command, ServerMessage.OK)
                    data = response.payload["data"]
                    self.assertEqual(set(data), {"player_id"})
                    self.assertGreater(data["player_id"], 0)
                    player_ids.append(data["player_id"])

                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "taken", nickname=" LAN ",
                ), ErrorCode.NICKNAME_EXISTS)
                guest = self.exchange(
                    peer, reader, ClientCommand.GUEST, "after-register", nickname="Khách",
                )
                self.assertIs(guest.command, ServerMessage.OK)
                self.assertEqual(guest.payload["data"]["role"], "GUEST")

        with psycopg.connect(database) as connection:
            accounts = connection.execute(
                """SELECT account_id, username, password_hash, password_salt,
                          password_iterations, role, status
                   FROM accounts ORDER BY account_id"""
            ).fetchall()
        self.assertEqual([row[0] for row in accounts], player_ids)
        self.assertEqual([row[1] for row in accounts], ["lan", "linh"])
        self.assertNotEqual(accounts[0][3], accounts[1][3])
        for _, _, digest, salt, iterations, role, status in accounts:
            self.assertEqual((role, status), ("PLAYER", "ACTIVE"))
            self.assertEqual(len(salt), 16)
            self.assertEqual(iterations, 600_000)
            self.assertEqual(digest, pbkdf2_hmac("sha256", password.encode(), salt, iterations))

    def test_duplicate_username_rejected_after_server_restart(self):
        database = self.account_db()
        import psycopg

        runtime, results = self.start_runtime(account_db=database)
        fields = {"username": "Ánh", "password": "Demo password 123!", "display_name": "Ánh"}
        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.negotiate(peer, reader)
                reply = self.exchange(peer, reader, ClientCommand.REGISTER, "original", **fields)
                self.assertIs(reply.command, ServerMessage.OK)
        runtime.request_shutdown()
        success, report = results.get(timeout=12)
        self.assertTrue(success, report)

        restarted, _ = self.start_runtime(account_db=database)
        with socket.create_connection(restarted.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.negotiate(peer, reader)
                fields["username"] = " a\u0301nh "
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.REGISTER, "duplicate", **fields,
                ), ErrorCode.USERNAME_EXISTS)
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.GUEST, "reserved", nickname="Ánh",
                ), ErrorCode.NICKNAME_EXISTS)
        with psycopg.connect(database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM accounts").fetchone(), (1,))

    def test_background_registration_allows_other_connections_and_drains_on_shutdown(self):
        database = self.account_db()
        import psycopg

        entered = threading.Event()
        release = threading.Event()

        def gated_derivation(password):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Registration test did not release the worker.")
            return derive_password(password)

        with patch("server.runtime.derive_password", side_effect=gated_derivation):
            runtime, results = self.start_runtime(account_db=database)
            address = runtime.network.server.bound_address
            try:
                with socket.create_connection(address, timeout=5) as first:
                    with first.makefile("rb") as reader:
                        self.negotiate(first, reader)
                        first.sendall(encode_message(ClientCommand.REGISTER, {
                            "req_id": "pending", "username": "Mây",
                            "password": "Demo password 456!", "display_name": "Mây",
                        }))
                        self.assertTrue(entered.wait(5))
                        self.assert_error(self.exchange(
                            first, reader, ClientCommand.GUEST, "same-socket", nickname="Khách",
                        ), ErrorCode.INVALID_STATE)
                        with socket.create_connection(address, timeout=5) as second:
                            with second.makefile("rb") as second_reader:
                                self.negotiate(second, second_reader)
                                self.assert_error(self.exchange(
                                    second, second_reader, ClientCommand.REGISTER, "competing",
                                    username="MÂY", password="Other demo password!", display_name="Mai",
                                ), ErrorCode.USERNAME_EXISTS)
                runtime.request_shutdown()
            finally:
                release.set()
            success, report = results.get(timeout=12)
            self.assertTrue(success, report)
            self.assertEqual(report.outstanding_jobs, 0)
            self.assertTrue(report.producers_quiesced)
        with psycopg.connect(database) as connection:
            self.assertEqual(connection.execute("SELECT username FROM accounts").fetchall(), [("mây",)])

    def test_database_failure_returns_error_without_closing_connection(self):
        database = self.account_db()
        import psycopg

        runtime, _ = self.start_runtime(account_db=database)
        with psycopg.connect(database) as connection:
            connection.execute("DROP TABLE accounts")

        with socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer:
            with peer.makefile("rb") as reader:
                self.negotiate(peer, reader)
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.REGISTER, "unavailable",
                    username="Lan", password="Demo password 789!", display_name="Lan",
                ), ErrorCode.DATABASE_UNAVAILABLE)
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.REGISTER, "retry",
                    username="Lan", password="Demo password 789!", display_name="Lan",
                ), ErrorCode.DATABASE_UNAVAILABLE)
                self.assert_error(self.exchange(
                    peer, reader, ClientCommand.LOGIN, "login",
                    username="Lan", password="Demo password 789!",
                ), ErrorCode.DATABASE_UNAVAILABLE)

    def register_login_account(self, peer, reader, *, username="Ánh", password=" Demo login 15! "):
        reply = self.exchange(
            peer, reader, ClientCommand.REGISTER, "register",
            username=username, password=password, display_name="Nguyễn Ánh",
        )
        self.assertIs(reply.command, ServerMessage.OK)
        return reply.payload["data"]["player_id"]

    def test_login_requires_postgresql_account_mode(self):
        runtime, _ = self.start_runtime(enable_guest=True)
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.negotiate(peer, reader)
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGIN, "disabled", username="Anh", password="demo",
            ), ErrorCode.FEATURE_DISABLED)

    def test_login_after_registration_uses_canonical_name_and_opens_player_session(self):
        runtime, _ = self.start_runtime(account_db=self.account_db())
        fields = {"username": " A\u0301NH ", "password": " Demo login 15! "}
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGIN, "before-hello", **fields,
            ), ErrorCode.INVALID_STATE)
            self.negotiate(peer, reader)
            player_id = self.register_login_account(peer, reader, password=fields["password"])
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGIN, "trimmed",
                **{**fields, "password": fields["password"].strip()},
            ), ErrorCode.INVALID_CREDENTIALS)
            reply = self.exchange(peer, reader, ClientCommand.LOGIN, "login", **fields)
            self.assertIs(reply.command, ServerMessage.OK)
            data = reply.payload["data"]
            self.assertTrue(data["session_id"])
            self.assertEqual(data, {
                "player_id": player_id, "session_id": data["session_id"],
                "display_name": "Nguyễn Ánh", "role": "PLAYER",
            })
            rooms = self.exchange(peer, reader, ClientCommand.LIST_ROOMS, "rooms", page=1)
            self.assertIs(rooms.command, ServerMessage.OK)
            self.assertEqual(rooms.payload["data"], {
                "page": 1, "page_size": 20, "total": 0, "rooms": [],
            })
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGIN, "again", **fields,
            ), ErrorCode.INVALID_STATE)

    def test_login_rejects_bad_credentials_and_locked_accounts_then_accepts_admin(self):
        database = self.account_db()
        import psycopg

        runtime, _ = self.start_runtime(account_db=database)
        password = "Admin demo 15!"
        salt = b"admin test salt!"
        iterations = 300_000
        digest = pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        with (
            socket.create_connection(runtime.network.server.bound_address, timeout=5) as peer,
            peer.makefile("rb") as reader,
        ):
            self.negotiate(peer, reader)
            player_id = self.register_login_account(peer, reader, username="Admin")
            with psycopg.connect(database) as connection:
                connection.execute(
                    """
                    UPDATE accounts SET role = 'ADMIN', status = 'LOCKED',
                        password_hash = %s, password_salt = %s, password_iterations = %s
                    WHERE account_id = %s
                    """,
                    (digest, salt, iterations, player_id),
                )
            unknown = self.exchange(
                peer, reader, ClientCommand.LOGIN, "unknown", username="Missing", password=password,
            )
            bad_password = self.exchange(
                peer, reader, ClientCommand.LOGIN, "bad", username="Admin", password="wrong",
            )
            self.assert_error(unknown, ErrorCode.INVALID_CREDENTIALS)
            self.assert_error(bad_password, ErrorCode.INVALID_CREDENTIALS)
            self.assertEqual(unknown.payload["message"], bad_password.payload["message"])
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LOGIN, "locked", username="Admin", password=password,
            ), ErrorCode.ACCOUNT_LOCKED)
            with psycopg.connect(database) as connection:
                connection.execute("UPDATE accounts SET status = 'ACTIVE'")

            reply = self.exchange(
                peer, reader, ClientCommand.LOGIN, "unlocked", username="Admin", password=password,
            )
            self.assertIs(reply.command, ServerMessage.OK)
            self.assertEqual(reply.payload["data"]["player_id"], player_id)
            self.assertEqual(reply.payload["data"]["role"], "ADMIN")
            self.assert_error(self.exchange(
                peer, reader, ClientCommand.LIST_ROOMS, "rooms", page=1,
            ), ErrorCode.FORBIDDEN)

    def test_competing_logins_open_one_session_and_disconnect_releases_it(self):
        runtime, _ = self.start_runtime(account_db=self.account_db())
        address = runtime.network.server.bound_address
        fields = {"username": "Ánh", "password": " Demo login 15! "}
        with (
            socket.create_connection(address, timeout=5) as first,
            first.makefile("rb") as first_reader,
            socket.create_connection(address, timeout=5) as second,
            second.makefile("rb") as second_reader,
        ):
            self.negotiate(first, first_reader)
            self.negotiate(second, second_reader)
            player_id = self.register_login_account(first, first_reader, **fields)
            peers = ((first, first_reader), (second, second_reader))
            for peer, _ in peers:
                peer.sendall(encode_message(ClientCommand.LOGIN, {"req_id": "compete", **fields}))
            replies = [self.read_reply(reader, ClientCommand.LOGIN, "compete") for _, reader in peers]
            self.assertCountEqual([reply.command for reply in replies], [ServerMessage.OK, ServerMessage.ERR])
            winner = next(i for i, reply in enumerate(replies) if reply.command is ServerMessage.OK)
            loser = 1 - winner
            self.assert_error(replies[loser], ErrorCode.ALREADY_LOGGED_IN)
            original = replies[winner].payload["data"]
            self.assertEqual(original["player_id"], player_id)

            winner_socket, _ = peers[winner]
            loser_socket, loser_reader = peers[loser]
            winner_socket.shutdown(socket.SHUT_RDWR)
            deadline = time.monotonic() + 5
            attempt = 0
            while time.monotonic() < deadline:
                attempt += 1
                reply = self.exchange(
                    loser_socket, loser_reader, ClientCommand.LOGIN, f"retry-{attempt}", **fields,
                )
                if reply.command is ServerMessage.OK:
                    self.assertEqual(reply.payload["data"]["player_id"], player_id)
                    self.assertNotEqual(reply.payload["data"]["session_id"], original["session_id"])
                    return
                self.assert_error(reply, ErrorCode.ALREADY_LOGGED_IN)
            self.fail("The disconnected account session was not released.")

    def test_account_logout_releases_session_and_allows_login_on_existing_tcp(self):
        runtime, _ = self.start_runtime(account_db=self.account_db())
        address = runtime.network.server.bound_address
        fields = {"username": "Ánh", "password": " Demo login 15! "}
        with (
            socket.create_connection(address, timeout=5) as first,
            first.makefile("rb") as first_reader,
            socket.create_connection(address, timeout=5) as second,
            second.makefile("rb") as second_reader,
        ):
            self.negotiate(first, first_reader)
            self.negotiate(second, second_reader)
            player_id = self.register_login_account(first, first_reader, **fields)
            active = self.exchange(first, first_reader, ClientCommand.LOGIN, "login", **fields)
            self.assertIs(active.command, ServerMessage.OK)
            self.assert_error(self.exchange(
                second, second_reader, ClientCommand.LOGIN, "occupied", **fields,
            ), ErrorCode.ALREADY_LOGGED_IN)

            logout = self.exchange(first, first_reader, ClientCommand.LOGOUT, "logout")
            self.assertIs(logout.command, ServerMessage.OK)
            self.assertEqual(logout.payload["data"], {})
            reused = self.exchange(first, first_reader, ClientCommand.LOGIN, "relogin", **fields)
            self.assertIs(reused.command, ServerMessage.OK)
            self.assertEqual(reused.payload["data"]["player_id"], player_id)
            self.assertNotEqual(reused.payload["data"]["session_id"],
                                active.payload["data"]["session_id"])

            logout = self.exchange(first, first_reader, ClientCommand.LOGOUT, "logout-again")
            self.assertIs(logout.command, ServerMessage.OK)
            moved = self.exchange(second, second_reader, ClientCommand.LOGIN, "released", **fields)
            self.assertIs(moved.command, ServerMessage.OK)
            self.assertEqual(moved.payload["data"]["player_id"], player_id)
            self.assertNotEqual(moved.payload["data"]["session_id"],
                                reused.payload["data"]["session_id"])

    def test_account_quit_closes_tcp_and_releases_player_session(self):
        runtime, _ = self.start_runtime(account_db=self.account_db())
        address = runtime.network.server.bound_address
        fields = {"username": "Ánh", "password": " Demo login 15! "}
        with (
            socket.create_connection(address, timeout=5) as first,
            first.makefile("rb") as first_reader,
            socket.create_connection(address, timeout=5) as second,
            second.makefile("rb") as second_reader,
        ):
            self.negotiate(first, first_reader)
            self.negotiate(second, second_reader)
            player_id = self.register_login_account(first, first_reader, **fields)
            first_login = self.exchange(first, first_reader, ClientCommand.LOGIN, "login", **fields)
            self.assertIs(first_login.command, ServerMessage.OK)

            quit_reply = self.exchange(first, first_reader, ClientCommand.QUIT, "quit")
            self.assertIs(quit_reply.command, ServerMessage.OK)
            self.assertEqual(quit_reply.payload["data"], {})
            self.assertEqual(first_reader.read(1), b"")

            second_login = self.exchange(second, second_reader, ClientCommand.LOGIN, "login", **fields)
            self.assertIs(second_login.command, ServerMessage.OK)
            self.assertEqual(second_login.payload["data"]["player_id"], player_id)
            self.assertNotEqual(first_login.payload["data"]["session_id"],
                                second_login.payload["data"]["session_id"])

    def test_login_worker_keeps_tcp_responsive_and_ignores_completion_after_disconnect(self):
        database = self.account_db()
        entered, release, disconnected = threading.Event(), threading.Event(), threading.Event()
        fields = {"username": "Ánh", "password": " Demo login 15! "}

        def gated_verify(*args):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Login test did not release the worker.")
            return verify_password(*args)

        with patch("server.runtime.verify_password", side_effect=gated_verify):
            runtime, _ = self.start_runtime(account_db=database)
            address = runtime.network.server.bound_address
            original_disconnect = runtime._sessions.disconnected

            def record_disconnect(connection_id):
                snapshot = original_disconnect(connection_id)
                disconnected.set()
                return snapshot

            try:
                with patch.object(runtime._sessions, "disconnected", side_effect=record_disconnect):
                    with (
                        socket.create_connection(address, timeout=5) as first,
                        first.makefile("rb") as first_reader,
                        socket.create_connection(address, timeout=5) as second,
                        second.makefile("rb") as second_reader,
                    ):
                        self.negotiate(first, first_reader)
                        player_id = self.register_login_account(first, first_reader, **fields)
                        first.sendall(encode_message(ClientCommand.LOGIN, {"req_id": "pending", **fields}))
                        self.assertTrue(entered.wait(5))
                        self.negotiate(second, second_reader)
                        self.assert_error(self.exchange(
                            first, first_reader, ClientCommand.GUEST, "pending-guest", nickname="Khách",
                        ), ErrorCode.INVALID_STATE)
                        first.shutdown(socket.SHUT_RDWR)
                        self.assertTrue(disconnected.wait(5))
                        release.set()
                        reply = self.exchange(
                            second, second_reader, ClientCommand.LOGIN, "after-close", **fields,
                        )
                        self.assertIs(reply.command, ServerMessage.OK)
                        self.assertEqual(reply.payload["data"]["player_id"], player_id)
            finally:
                release.set()
