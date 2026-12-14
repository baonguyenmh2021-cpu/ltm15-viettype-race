"""One-command black-box test suite against a running VTRP server (--host, --port).

Usage:
    python -m tests.blackbox_suite --host 127.0.0.1 --port 9012
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
import socket
import sys
import threading
import time
import unicodedata
from uuid import uuid4

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client.features.auth.controller import AuthController, AuthError
from client.features.chat.controller import ChatController
from client.features.lobby.controller import LobbyController, LobbyError
from client.features.practice.controller import PracticeController
from client.features.ranking.controller import RankingController, RankingError
from client.network.client_session import ClientSession
from common.commands import ClientCommand, ServerMessage
from common.constants import PROTOCOL_VERSION
from common.enums import Difficulty, ParticipantState, Role, RoomType
from common.error_codes import ErrorCode
from common.protocol import DecodedMessage, decode_message, encode_message


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    title: str
    passed: bool
    detail: str = ""


class _RawPeer:
    """Minimal raw TCP helper with strict per-read socket timeout."""

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._reader = self._sock.makefile("rb")

    def send_raw(self, data: bytes) -> None:
        self._sock.sendall(data)

    def send(self, command: ClientCommand, payload: dict[str, object]) -> None:
        self._sock.sendall(encode_message(command, payload))

    def recv(self) -> DecodedMessage:
        line = self._reader.readline()
        if not line:
            raise EOFError("Connection closed by server")
        if not line.endswith(b"\n"):
            raise ValueError("Incomplete frame")
        return decode_message(line[:-1], from_client=False)

    def expect_closed(self) -> bool:
        try:
            return self._reader.read(1) == b""
        except (ConnectionResetError, ConnectionAbortedError, OSError):
            return True

    def close(self) -> None:
        try:
            self._reader.close()
        finally:
            self._sock.close()


class _LobbyWatcher:
    """Buffered race-event waiter that never discards co-arrived events."""

    def __init__(self, lobby: LobbyController, room_id: str) -> None:
        self.lobby = lobby
        self.room_id = room_id
        self.events: list[DecodedMessage] = []

    def wait_for(self, command: ServerMessage, *, timeout: float) -> DecodedMessage:
        for idx, ev in enumerate(self.events):
            if ev.command is command:
                return self.events.pop(idx)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.lobby.poll_room(self.room_id)
            self.events.extend(self.lobby.poll_race_events())
            for idx, ev in enumerate(self.events):
                if ev.command is command:
                    return self.events.pop(idx)
            time.sleep(0.02)
        got = [ev.command.value for ev in self.events]
        raise TimeoutError(f"Timed out waiting for {command.value}; buffered={got}")


def _wait_practice_event(
    practice: PracticeController,
    command: ServerMessage,
    *,
    timeout: float,
) -> list[DecodedMessage]:
    collected: list[DecodedMessage] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = practice.poll_events()
        if events:
            collected.extend(events)
            if any(event.command is command for event in collected):
                return collected
        time.sleep(0.02)
    raise TimeoutError(f"Timed out waiting for {command.value}")


def _wait_chat_event(
    chat: ChatController,
    predicate: Callable[[DecodedMessage], bool],
    *,
    timeout: float,
) -> DecodedMessage:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for event in chat.poll_events():
            if predicate(event):
                return event
        time.sleep(0.02)
    raise TimeoutError("Timed out waiting for chat event")


def _open_session(
    stack: ExitStack,
    host: str,
    port: int,
    timeout: float,
) -> ClientSession:
    session = ClientSession(host, port, connect_timeout=timeout, io_timeout=timeout)
    session.connect()
    stack.callback(session.close)
    return session


def run_blackbox_suite(
    host: str,
    port: int,
    *,
    timeout: float = 8.0,
    verbose: bool = True,
) -> list[CaseResult]:
    """Execute >= 17 end-to-end black-box checks against a running VTRP server."""
    tag = uuid4().hex[:6]
    results: list[CaseResult] = []
    race_wait_timeout = max(timeout, 8.0)

    def record(case_id: str, title: str, fn: Callable[[], str | None]) -> None:
        try:
            note = fn() or "OK"
            res = CaseResult(case_id, title, True, note)
        except Exception as exc:
            res = CaseResult(case_id, title, False, str(exc))
        results.append(res)
        if verbose:
            label = "Đạt" if res.passed else "SAI"
            print(f"[{label}] {res.case_id} - {res.title}: {res.detail}")

    # Shared credentials for BB-07 -> BB-12/BB-17
    player_user = f"bb_u_{tag}"
    player_pass = "MatKhauManh123!"
    player_name = f"Player {tag}"

    # BB-01: Valid HELLO handshake
    def bb01() -> str:
        peer = _RawPeer(host, port, timeout)
        try:
            peer.send(ClientCommand.HELLO, {"req_id": "bb01", "version": PROTOCOL_VERSION})
            reply = peer.recv()
            assert reply.command is ServerMessage.OK, f"Expected OK, got {reply.command}"
            data = reply.payload.get("data", {})
            assert data.get("version") == PROTOCOL_VERSION, f"Bad version: {data}"
            return f"server={data.get('server_name')}"
        finally:
            peer.close()

    # BB-02: Wrong protocol version and duplicate HELLO
    def bb02() -> str:
        p1 = _RawPeer(host, port, timeout)
        try:
            p1.send(ClientCommand.HELLO, {"req_id": "bb02a", "version": "9.9"})
            r1 = p1.recv()
            assert r1.command is ServerMessage.ERR and r1.error_code == ErrorCode.VERSION_MISMATCH, r1
        finally:
            p1.close()

        p2 = _RawPeer(host, port, timeout)
        try:
            p2.send(ClientCommand.HELLO, {"req_id": "bb02b", "version": PROTOCOL_VERSION})
            assert p2.recv().command is ServerMessage.OK
            p2.send(ClientCommand.HELLO, {"req_id": "bb02c", "version": PROTOCOL_VERSION})
            r2 = p2.recv()
            assert r2.command is ServerMessage.ERR and r2.error_code == ErrorCode.INVALID_STATE, r2
            return "Từ chối đúng VERSION_MISMATCH & duplicate HELLO"
        finally:
            p2.close()

    # BB-03: Malformed JSON & invalid UTF-8 bytes do not crash server
    def bb03() -> str:
        bad1 = _RawPeer(host, port, timeout)
        try:
            bad1.send_raw(b"HELLO|{broken_json\n")
            assert bad1.expect_closed(), "Expected socket closed on invalid JSON frame"
        finally:
            bad1.close()

        bad2 = _RawPeer(host, port, timeout)
        try:
            bad2.send_raw(b"\xff\xfe\xfd\n")
            assert bad2.expect_closed(), "Expected socket closed on invalid UTF-8 bytes"
        finally:
            bad2.close()

        # Verify server still accepts healthy connection afterwards.
        ok = _RawPeer(host, port, timeout)
        try:
            ok.send(ClientCommand.HELLO, {"req_id": "bb03-ok", "version": PROTOCOL_VERSION})
            assert ok.recv().command is ServerMessage.OK
            return "Server cô lập frame hỏng, vẫn phục vụ client mới"
        finally:
            ok.close()

    # BB-04: Command before HELLO & unknown command
    def bb04() -> str:
        p1 = _RawPeer(host, port, timeout)
        try:
            p1.send(ClientCommand.LIST_ROOMS, {"req_id": "bb04a", "page": 1})
            r1 = p1.recv()
            assert r1.command is ServerMessage.ERR and r1.error_code == ErrorCode.INVALID_STATE, r1
        finally:
            p1.close()

        p2 = _RawPeer(host, port, timeout)
        try:
            p2.send_raw(b'BOGUS|{"req_id":"bb04b"}\n')
            assert p2.expect_closed(), "Expected unknown command frame to close peer"
            return "Chặn đúng lệnh trước HELLO và lệnh lạ"
        finally:
            p2.close()

    # BB-05: Unauthenticated command after HELLO returns UNAUTHENTICATED
    def bb05() -> str:
        peer = _RawPeer(host, port, timeout)
        try:
            peer.send(ClientCommand.HELLO, {"req_id": "bb05a", "version": PROTOCOL_VERSION})
            assert peer.recv().command is ServerMessage.OK
            peer.send(ClientCommand.CREATE, {
                "req_id": "bb05b",
                "room_name": "Unauth",
                "capacity": 2,
                "room_type": RoomType.PUBLIC.value,
                "difficulty": Difficulty.EASY.value,
            })
            r = peer.recv()
            assert r.command is ServerMessage.ERR and r.error_code == ErrorCode.UNAUTHENTICATED, r
            return "Trả ERR UNAUTHENTICATED"
        finally:
            peer.close()

    # BB-06: Guest login + duplicate online nickname rejected
    def bb06() -> str:
        nick = f"Khach{tag}"
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = _open_session(stack, host, port, timeout)
            id1 = AuthController(s1).enter_guest(nick)
            assert id1.role is Role.GUEST
            try:
                AuthController(s2).enter_guest(nick.lower())
                raise AssertionError("Duplicate guest nickname was unexpectedly allowed")
            except AuthError:
                return f"Guest '{nick}' hợp lệ, chặn trùng nickname"

    # BB-07: REGISTER + LOGOUT + LOGIN canonical NFC/case-insensitive username
    def bb07() -> str:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            auth = AuthController(s1)
            pid = auth.register(player_user, player_name, player_pass)
            ident = auth.login(player_user.upper(), player_pass)
            assert ident.role is Role.PLAYER and ident.player_id == pid
            auth.logout()
            ident2 = auth.login(unicodedata.normalize("NFD", player_user), player_pass)
            assert ident2.player_id == pid
            return f"player_id={pid}"

    # BB-08: LIST_ONLINE + CHAT_GLOBAL + CHAT_PRIVATE
    def bb08() -> str:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = _open_session(stack, host, port, timeout)
            id1 = AuthController(s1).enter_guest(f"ChatA{tag}")
            id2 = AuthController(s2).enter_guest(f"ChatB{tag}")
            c1, c2 = ChatController(s1), ChatController(s2)
            stack.callback(c1.close)
            stack.callback(c2.close)

            online = c1.list_online()
            online_ids = {u.session_id for u in online}
            assert id1.session_id in online_ids and id2.session_id in online_ids

            c1.send_global_chat(f"Chào chung {tag}")
            ev_g = _wait_chat_event(
                c2,
                lambda e: e.command is ServerMessage.GLOBAL_MESSAGE and tag in str(e.payload.get("content")),
                timeout=timeout,
            )
            assert ev_g.payload["sender_id"] == id1.session_id

            c1.send_private_chat(id2.session_id, f"Mật {tag}")
            ev_p = _wait_chat_event(
                c2,
                lambda e: e.command is ServerMessage.PRIVATE_MESSAGE and tag in str(e.payload.get("content")),
                timeout=timeout,
            )
            assert ev_p.payload["sender_id"] == id1.session_id
            return "LIST_ONLINE + CHAT_GLOBAL + CHAT_PRIVATE nhận đủ"

    # BB-09: CREATE PRIVATE room + LIST_ROOMS + wrong/right password JOIN
    def bb09() -> str:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = _open_session(stack, host, port, timeout)
            AuthController(s1).enter_guest(f"Host{tag}")
            AuthController(s2).enter_guest(f"Joiner{tag}")
            l1, l2 = LobbyController(s1), LobbyController(s2)
            stack.callback(l1.close)
            stack.callback(l2.close)

            room = l1.create_room(
                name=f"Rieng {tag}",
                capacity=3,
                room_type=RoomType.PRIVATE,
                difficulty=Difficulty.EASY,
                password="secret",
            )
            listed = l2.list_rooms(search=tag)
            assert any(r.room_id == room.room_id for r in listed.rooms)

            try:
                l2.join_room(room.room_id, "wrong")
                raise AssertionError("Wrong password should fail")
            except LobbyError as err:
                assert err.code == ErrorCode.WRONG_ROOM_PASSWORD, err

            joined = l2.join_room(room.room_id, "secret")
            assert len(joined.members) == 2
            l2.leave_room(room.room_id)
            l1.leave_room(room.room_id)
            return f"room={room.room_id}"

    # BB-10: Authorization checks (NOT_ROOM_HOST and GUEST FORBIDDEN on profile)
    def bb10() -> str:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = _open_session(stack, host, port, timeout)
            AuthController(s1).enter_guest(f"AuthH{tag}")
            AuthController(s2).enter_guest(f"AuthG{tag}")
            l1, l2 = LobbyController(s1), LobbyController(s2)
            stack.callback(l1.close)
            stack.callback(l2.close)

            room = l1.create_room(
                name=f"Quyen {tag}", capacity=2, room_type=RoomType.PUBLIC,
                difficulty=Difficulty.EASY, password=None,
            )
            l2.join_room(room.room_id, None)
            try:
                l2.set_difficulty(room.room_id, Difficulty.HARD)
                raise AssertionError("Non-host SET_DIFFICULTY should fail")
            except LobbyError as err:
                assert err.code == ErrorCode.NOT_ROOM_HOST, err

            try:
                RankingController(s2).get_profile()
                raise AssertionError("Guest GET_PROFILE should fail")
            except RankingError as err:
                assert err.code == ErrorCode.FORBIDDEN, err

            l2.leave_room(room.room_id)
            l1.leave_room(room.room_id)
            return "Chặn đúng NOT_ROOM_HOST và GUEST FORBIDDEN"

    # BB-11, BB-12, BB-13: Single race verifying FINISH-before-GO, NFD==NFC 100%,
    # short FINISH rejected, and wrong first char without cascading error + DB persistence!
    def bb11_to_13_race() -> None:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = _open_session(stack, host, port, timeout)
            AuthController(s1).login(player_user, player_pass)
            AuthController(s2).enter_guest(f"RacerB{tag}")
            l1, l2 = LobbyController(s1), LobbyController(s2)
            stack.callback(l1.close)
            stack.callback(l2.close)

            room = l1.create_room(
                name=f"DuaNFC {tag}", capacity=2, room_type=RoomType.PUBLIC,
                difficulty=Difficulty.EASY, password=None,
            )
            l2.join_room(room.room_id, None)
            l1.set_ready(room.room_id, True)
            l2.set_ready(room.room_id, True)

            w1, w2 = _LobbyWatcher(l1, room.room_id), _LobbyWatcher(l2, room.room_id)
            text_msg = w1.wait_for(ServerMessage.TEXT, timeout=race_wait_timeout)
            race_id = str(text_msg.payload["race_id"])
            content = str(text_msg.payload["content"])

            # BB-11: FINISH before GO
            def bb11() -> str:
                try:
                    l1.submit_finish(race_id, content)
                    raise AssertionError("FINISH before GO must fail")
                except LobbyError as err:
                    assert err.code == ErrorCode.INVALID_STATE, err
                    return "FINISH trước GO trả ERR INVALID_STATE"

            record("BB-11", "FINISH trước GO bị từ chối", bb11)

            w1.wait_for(ServerMessage.GO, timeout=race_wait_timeout)
            w2.wait_for(ServerMessage.GO, timeout=race_wait_timeout)

            # BB-12: NFD text equals NFC target -> 100.0% accuracy
            def bb12() -> str:
                nfd_content = unicodedata.normalize("NFD", content)
                res = l1.submit_finish(race_id, nfd_content)
                assert res.status is ParticipantState.COMPLETED and res.accuracy == 100.0, res
                assert res.rank == 1
                return f"accuracy={res.accuracy}%, wpm={res.wpm}"

            record("BB-12", "Nộp chuỗi NFD khớp đoạn văn NFC đạt 100%", bb12)

            # BB-13: Short FINISH rejected; mistyped first char still completes cleanly
            def bb13() -> str:
                try:
                    l2.submit_finish(race_id, content[:10])
                    raise AssertionError("Short FINISH must fail")
                except LobbyError as err:
                    assert err.code == ErrorCode.INVALID_FINISH_LENGTH, err

                res2 = l2.submit_finish(race_id, "x" + content[1:])
                assert res2.status is ParticipantState.COMPLETED and res2.rank == 2, res2
                assert res2.accuracy is not None and res2.accuracy < 100.0
                return f"rank={res2.rank}, accuracy={res2.accuracy}%"

            record("BB-13", "Chặn FINISH thiếu chữ & chống lệch dây chuyền", bb13)

            w1.wait_for(ServerMessage.RESULT, timeout=race_wait_timeout)
            l2.leave_room(room.room_id)
            l1.leave_room(room.room_id)

    # BB-14: Concurrent finish via Barrier(2) -> unique ranks {1, 2}
    def bb14() -> str:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = _open_session(stack, host, port, timeout)
            AuthController(s1).enter_guest(f"TieA{tag}")
            AuthController(s2).enter_guest(f"TieB{tag}")
            l1, l2 = LobbyController(s1), LobbyController(s2)
            stack.callback(l1.close)
            stack.callback(l2.close)

            room = l1.create_room(
                name=f"Tie {tag}", capacity=2, room_type=RoomType.PUBLIC,
                difficulty=Difficulty.EASY, password=None,
            )
            l2.join_room(room.room_id, None)
            l1.set_ready(room.room_id, True)
            l2.set_ready(room.room_id, True)

            w1, w2 = _LobbyWatcher(l1, room.room_id), _LobbyWatcher(l2, room.room_id)
            text_msg = w1.wait_for(ServerMessage.TEXT, timeout=race_wait_timeout)
            race_id = str(text_msg.payload["race_id"])
            content = str(text_msg.payload["content"])
            w1.wait_for(ServerMessage.GO, timeout=race_wait_timeout)
            w2.wait_for(ServerMessage.GO, timeout=race_wait_timeout)

            barrier = threading.Barrier(2)
            out: dict[str, int | None] = {}
            errs: list[BaseException] = []

            def run_finish(key: str, lobby: LobbyController) -> None:
                try:
                    barrier.wait(timeout=timeout)
                    res = lobby.submit_finish(race_id, content)
                    out[key] = res.rank
                except BaseException as exc:
                    errs.append(exc)

            t1 = threading.Thread(target=run_finish, args=("a", l1))
            t2 = threading.Thread(target=run_finish, args=("b", l2))
            t1.start()
            t2.start()
            t1.join(timeout=timeout + 2)
            t2.join(timeout=timeout + 2)
            assert not errs, f"Concurrent finish failed: {errs}"
            assert {out.get("a"), out.get("b")} == {1, 2}, out
            w1.wait_for(ServerMessage.RESULT, timeout=race_wait_timeout)
            l2.leave_room(room.room_id)
            l1.leave_room(room.room_id)
            return f"ranks={sorted((out['a'], out['b']))}"

    # BB-15: Client disconnects mid-race -> DNF & race still finishes
    def bb15() -> str:
        with ExitStack() as stack:
            s1 = _open_session(stack, host, port, timeout)
            s2 = ClientSession(host, port, connect_timeout=timeout, io_timeout=timeout)
            s2.connect()
            try:
                AuthController(s1).enter_guest(f"Stay{tag}")
                AuthController(s2).enter_guest(f"Drop{tag}")
                l1, l2 = LobbyController(s1), LobbyController(s2)
                stack.callback(l1.close)

                room = l1.create_room(
                    name=f"Drop {tag}", capacity=2, room_type=RoomType.PUBLIC,
                    difficulty=Difficulty.EASY, password=None,
                )
                l2.join_room(room.room_id, None)
                l1.set_ready(room.room_id, True)
                l2.set_ready(room.room_id, True)

                w1, w2 = _LobbyWatcher(l1, room.room_id), _LobbyWatcher(l2, room.room_id)
                text_msg = w1.wait_for(ServerMessage.TEXT, timeout=race_wait_timeout)
                race_id = str(text_msg.payload["race_id"])
                content = str(text_msg.payload["content"])
                w1.wait_for(ServerMessage.GO, timeout=race_wait_timeout)
                w2.wait_for(ServerMessage.GO, timeout=race_wait_timeout)

                # Drop second client abruptly while racing.
                l2.close()
                s2.close()
                res1 = l1.submit_finish(race_id, content)
                assert res1.status is ParticipantState.COMPLETED and res1.rank == 1
                result_msg = w1.wait_for(ServerMessage.RESULT, timeout=race_wait_timeout)
                statuses = {row["name"]: row["status"] for row in result_msg.payload["results"]}
                assert statuses[f"Drop{tag}"] == ParticipantState.DNF.value, statuses
                l1.leave_room(room.room_id)
                return f"statuses={statuses}"
            finally:
                s2.close()

    # BB-16: 6 concurrent clients querying simultaneously
    def bb16() -> str:
        client_count = 6
        barrier = threading.Barrier(client_count)
        errors: list[BaseException] = []

        def worker(idx: int) -> None:
            session = ClientSession(host, port, connect_timeout=timeout, io_timeout=timeout)
            try:
                session.connect()
                AuthController(session).enter_guest(f"Multi{idx}_{tag}")
                lobby = LobbyController(session)
                barrier.wait(timeout=timeout)
                for _ in range(3):
                    lobby.list_rooms(page=1)
                lobby.close()
            except BaseException as exc:
                errors.append(exc)
            finally:
                session.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(client_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=timeout + 3)
        assert not any(t.is_alive() for t in threads), "Worker thread hung"
        assert not errors, f"Concurrent errors: {errors}"
        return f"{client_count} clients × 3 requests đồng thời ổn định"

    # BB-17: Solo practice & persisted leaderboard/history/records queries
    def bb17() -> str:
        with ExitStack() as stack:
            s = _open_session(stack, host, port, timeout)
            AuthController(s).login(player_user, player_pass)
            practice = PracticeController(s)
            stack.callback(practice.close)

            started = practice.start(Difficulty.EASY, with_ghost=False)
            events = _wait_practice_event(
                practice, ServerMessage.PRACTICE_GO, timeout=race_wait_timeout,
            )
            text_ev = next(e for e in events if e.command is ServerMessage.PRACTICE_TEXT)
            fin = practice.finish(started.practice_id, str(text_ev.payload["content"]))
            assert fin.status == "COMPLETED" and fin.saved, fin

            # Poll briefly until async DbWriter commits both race and solo results.
            ranking = RankingController(s)
            today_vn = (datetime.now(UTC) + timedelta(hours=7)).date()
            week_start = (today_vn - timedelta(days=today_vn.weekday())).isoformat()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                hist = ranking.get_history(page=1)
                prac_hist = practice.get_history(page=1)
                records = ranking.get_records()
                board = ranking.get_leaderboard(week_start=week_start, page=1)
                if (
                    hist.total >= 1
                    and prac_hist.total >= 1
                    and records.best_wpm is not None
                    and board.total >= 1
                ):
                    return (
                        f"history={hist.total}, solo={prac_hist.total}, "
                        f"leaderboard={board.total}"
                    )
                time.sleep(0.05)
            raise TimeoutError("Persisted history/records/leaderboard not visible before timeout")

    record("BB-01", "Kết nối TCP + HANDSHAKE HELLO VTRP 1.0", bb01)
    record("BB-02", "Lỗi giao thức: sai version & gửi trùng HELLO", bb02)
    record("BB-03", "Dữ liệu hỏng: JSON lỗi & UTF-8 sai không sập Server", bb03)
    record("BB-04", "Lệnh trước HELLO & tên lệnh lạ bị từ chối", bb04)
    record("BB-05", "Chưa xác thực gọi lệnh nghiệp vụ trả UNAUTHENTICATED", bb05)
    record("BB-06", "GUEST hợp lệ & chặn trùng nickname đang online", bb06)
    record("BB-07", "REGISTER, LOGOUT & LOGIN bất biến chữ hoa/NFD", bb07)
    record("BB-08", "LIST_ONLINE, CHAT_GLOBAL & CHAT_PRIVATE thời gian thực", bb08)
    record("BB-09", "CREATE phòng PRIVATE, LIST_ROOMS & kiểm tra mật khẩu JOIN", bb09)
    record("BB-10", "Phân quyền: NOT_ROOM_HOST & GUEST bị FORBIDDEN", bb10)
    bb11_to_13_race()
    record("BB-14", "Hai người về đích gần như cùng lúc (Barrier -> rank {1, 2})", bb14)
    record("BB-15", "Client mất kết nối giữa trận chuyển DNF & trận vẫn xong", bb15)
    record("BB-16", "Nhiều client (6 kết nối) gửi yêu cầu đồng thời", bb16)
    record("BB-17", "Lưu trữ bền vững: Race History, Records, Leaderboard & Solo Practice", bb17)

    passed_count = sum(1 for r in results if r.passed)
    failed_count = len(results) - passed_count
    if verbose:
        print(f"Tổng kết: {passed_count}/{len(results)} ca Đạt ({failed_count} SAI).")
    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LTM15 Black-Box Verification Suite")
    parser.add_argument("--host", default="127.0.0.1", help="Target VTRP server host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=9012, help="Target VTRP server TCP port (default: 9012)")
    parser.add_argument("--timeout", type=float, default=8.0, help="Per-read network timeout in seconds")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    results = run_blackbox_suite(args.host, args.port, timeout=args.timeout, verbose=True)
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
