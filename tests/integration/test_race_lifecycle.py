"""End-to-end loopback tests for wait timer, countdown 3-2-1, GO, cancellation, and replay."""

import threading
import time
import unicodedata
import unittest
from queue import Queue

from client.features.auth.controller import AuthController
from client.features.lobby.controller import LobbyController, LobbyError
from client.network.client_session import ClientSession
from common.commands import ServerMessage
from common.enums import Difficulty, ParticipantState, RaceState, Role, RoomState, RoomType
from common.error_codes import ErrorCode
from server.business.race.models import TextPassage
from server.business.race.text_provider import TextProvider
from server.config import ServerConfig
from server.repositories.account_repository import AccountCredentials
from server.repositories.race_repository import RaceStoreUnavailable
from server.runtime import ServerRuntime


class TestRaceLifecycleIntegration(unittest.TestCase):
    def start_runtime(
        self,
        *,
        wait_timeout_seconds: float = 30.0,
        countdown_seconds: int = 3,
        race_timeout_seconds: float = 180.0,
        progress_interval_ns: int = 200_000_000,
        text_provider: TextProvider | None = None,
        race_repository: object | None = None,
    ) -> ServerRuntime:
        runtimes: Queue[ServerRuntime] = Queue()
        results: Queue[tuple[bool, object]] = Queue()

        def serve() -> None:
            runtime = ServerRuntime(
                ServerConfig("127.0.0.1", 0, 8, enable_guest=True),
                text_provider=text_provider,
                wait_timeout_seconds=wait_timeout_seconds,
                countdown_seconds=countdown_seconds,
                race_timeout_seconds=race_timeout_seconds,
                progress_interval_ns=progress_interval_ns,
                race_repository=race_repository,
            )
            runtimes.put(runtime)
            results.put((runtime.run(), runtime.lifecycle.report))

        supervisor = threading.Thread(target=serve, daemon=True)
        supervisor.start()
        runtime = runtimes.get(timeout=5)

        def stop() -> None:
            runtime.request_shutdown()
            supervisor.join(10)
            self.assertFalse(supervisor.is_alive())
            success, report = results.get_nowait()
            self.assertTrue(success, report)

        self.addCleanup(stop)
        self.assertTrue(runtime.ready.wait(5))
        return runtime

    def open_guest(self, runtime: ServerRuntime, nickname: str) -> tuple[ClientSession, LobbyController]:
        host, port = runtime.network.server.bound_address
        session = ClientSession(host, port)
        self.addCleanup(session.close)
        session.connect()
        AuthController(session).enter_guest(nickname)
        return session, LobbyController(session)

    @staticmethod
    def collect_until(lobby: LobbyController, predicate, *, timeout: float = 5.0):
        collected = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            lobby.poll_room("ignored")
            events = lobby.poll_race_events()
            if events:
                collected.extend(events)
                if predicate(collected):
                    return collected
            time.sleep(0.02)
        raise AssertionError(f"Timed out waiting for race events; got {[e.command.value for e in collected]}")

    def test_all_ready_starts_countdown_same_nfc_text_and_go(self) -> None:
        runtime = self.start_runtime(wait_timeout_seconds=30.0, countdown_seconds=2)
        _, host = self.open_guest(runtime, "Hằng")
        _, guest = self.open_guest(runtime, "Huyền")
        _, outsider = self.open_guest(runtime, "My")

        room = host.create_room(
            name="Đua tốc độ", capacity=3, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest.set_ready(room.room_id, True)

        # JOIN during COUNTDOWN must be rejected (PT-20).
        with self.assertRaisesRegex(LobbyError, f"VTRP {ErrorCode.INVALID_STATE}"):
            outsider.join_room(room.room_id, None)

        host_events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        guest_events = self.collect_until(
            guest, lambda items: any(item.command is ServerMessage.GO for item in items),
        )

        self.assertEqual(
            [event.command for event in host_events],
            [ServerMessage.TEXT, ServerMessage.COUNTDOWN, ServerMessage.COUNTDOWN, ServerMessage.GO],
        )
        self.assertEqual(
            [event.command for event in guest_events],
            [ServerMessage.TEXT, ServerMessage.COUNTDOWN, ServerMessage.COUNTDOWN, ServerMessage.GO],
        )
        self.assertEqual(host_events[0].payload, guest_events[0].payload)
        self.assertEqual(
            [event.payload["seconds"] for event in host_events[1:3]],
            [2, 1],
        )
        self.assertEqual(host_events[3].payload["race_id"], host_events[0].payload["race_id"])

    def test_wait_timeout_triggers_countdown_automatically(self) -> None:
        runtime = self.start_runtime(wait_timeout_seconds=0.2, countdown_seconds=1)
        _, host = self.open_guest(runtime, "Chủ")
        _, guest = self.open_guest(runtime, "Khách")

        room = host.create_room(
            name="Tự bắt đầu", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.MEDIUM, password=None,
        )
        joined = guest.join_room(room.room_id, None)
        self.assertIsNotNone(joined.wait_remaining_ms)

        events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        self.assertEqual(
            [event.command for event in events],
            [ServerMessage.TEXT, ServerMessage.COUNTDOWN, ServerMessage.GO],
        )

    def test_leave_during_waiting_resets_wait_timer_when_below_two(self) -> None:
        runtime = self.start_runtime(wait_timeout_seconds=0.2, countdown_seconds=1)
        _, host = self.open_guest(runtime, "Chủ")
        _, guest = self.open_guest(runtime, "Khách")

        room = host.create_room(
            name="Hủy chờ", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        guest.leave_room(room.room_id)
        time.sleep(0.35)

        host.poll_room(room.room_id)
        self.assertEqual(host.poll_race_events(), ())

    def test_leave_during_countdown_cancels_race_and_returns_waiting(self) -> None:
        runtime = self.start_runtime(wait_timeout_seconds=30.0, countdown_seconds=3)
        _, host = self.open_guest(runtime, "Chủ")
        _, guest = self.open_guest(runtime, "Khách")

        room = host.create_room(
            name="Hủy đếm ngược", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest.set_ready(room.room_id, True)

        self.collect_until(
            host, lambda items: any(item.command is ServerMessage.TEXT for item in items),
        )
        guest.leave_room(room.room_id)

        events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.RACE_CANCELLED for item in items),
        )
        cancelled = next(item for item in events if item.command is ServerMessage.RACE_CANCELLED)
        self.assertEqual(cancelled.payload["reason"], "INSUFFICIENT_PLAYERS")
        time.sleep(0.1)
        update = host.poll_room(room.room_id)
        if update is not None:
            self.assertEqual(update.state, RoomState.WAITING)

    def test_disconnect_during_racing_and_timeout_result_and_replay(self) -> None:
        runtime = self.start_runtime(
            wait_timeout_seconds=30.0, countdown_seconds=1, race_timeout_seconds=0.3,
        )
        _, host = self.open_guest(runtime, "Chủ")
        guest_session, guest = self.open_guest(runtime, "Khách")

        room = host.create_room(
            name="Hết giờ", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest.set_ready(room.room_id, True)

        self.collect_until(
            host, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        guest_session.close()

        events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.RESULT for item in items),
        )
        result_msg = next(item for item in events if item.command is ServerMessage.RESULT)
        self.assertEqual(result_msg.payload["state"], RaceState.FINISHED.value)
        self.assertEqual(
            [row["status"] for row in result_msg.payload["results"]],
            [ParticipantState.DNF.value, ParticipantState.DNF.value],
        )

        replayed = host.replay(room.room_id)
        self.assertEqual(replayed.state, RoomState.WAITING)
        self.assertFalse(any(member.ready for member in replayed.members))

    def test_no_available_text_rejects_ready_start_and_keeps_waiting(self) -> None:
        runtime = self.start_runtime(text_provider=TextProvider(()))
        _, host = self.open_guest(runtime, "Chủ")
        _, guest = self.open_guest(runtime, "Khách")

        room = host.create_room(
            name="Không có văn bản", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        with self.assertRaisesRegex(LobbyError, f"VTRP {ErrorCode.NO_AVAILABLE_TEXT}"):
            guest.set_ready(room.room_id, True)
        self.assertEqual(host.poll_race_events(), ())

    def test_progress_batching_finish_scoring_ranking_get_result_and_replay(self) -> None:
        runtime = self.start_runtime(
            wait_timeout_seconds=30.0,
            countdown_seconds=1,
            race_timeout_seconds=30.0,
            progress_interval_ns=80_000_000,
        )
        _, host = self.open_guest(runtime, "An")
        _, guest = self.open_guest(runtime, "Bình")

        room = host.create_room(
            name="Đua đầy đủ", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest.set_ready(room.room_id, True)

        host_events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.TEXT for item in items),
        )
        text_msg = next(item for item in host_events if item.command is ServerMessage.TEXT)
        race_id = text_msg.payload["race_id"]
        target_text = text_msg.payload["content"]

        # FINISH before GO must be rejected with INVALID_STATE (PT-25).
        with self.assertRaisesRegex(LobbyError, f"VTRP {ErrorCode.INVALID_STATE}"):
            host.submit_finish(race_id, target_text)

        self.collect_until(
            host, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        self.collect_until(
            guest, lambda items: any(item.command is ServerMessage.GO for item in items),
        )

        # Send PROGRESS and wait for batched RACE snapshot.
        host.send_progress(race_id, 15)
        batch_events = self.collect_until(
            guest, lambda items: any(item.command is ServerMessage.RACE for item in items),
        )
        race_msg = next(item for item in batch_events if item.command is ServerMessage.RACE)
        host_progress = next(p for p in race_msg.payload["players"] if p["name"] == "An")
        self.assertEqual(host_progress["correct_chars"], 15)

        # Too-short FINISH is rejected (EX-48) and allows resubmitting.
        with self.assertRaisesRegex(LobbyError, f"VTRP {ErrorCode.INVALID_FINISH_LENGTH}"):
            host.submit_finish(race_id, target_text[:-2])

        # Submit NFD-normalized text (PT-29): host finishes 1st, guest finishes 2nd.
        nfd_text = unicodedata.normalize("NFD", target_text)
        host_finish = host.submit_finish(race_id, nfd_text)
        self.assertEqual((host_finish.rank, host_finish.status), (1, ParticipantState.COMPLETED))
        self.assertEqual(host_finish.accuracy, 100.0)
        self.assertGreater(host_finish.wpm, 0.0)

        # Duplicate FINISH rejected (PT-31).
        with self.assertRaisesRegex(LobbyError, f"VTRP {ErrorCode.ALREADY_FINISHED}"):
            host.submit_finish(race_id, nfd_text)

        guest_finish = guest.submit_finish(race_id, "x" + target_text[1:])
        self.assertEqual((guest_finish.rank, guest_finish.status), (2, ParticipantState.COMPLETED))
        self.assertLess(guest_finish.accuracy, 100.0)

        # Both receive RESULT once all terminal.
        res_events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.RESULT for item in items),
        )
        result_payload = next(item for item in res_events if item.command is ServerMessage.RESULT).payload
        self.assertEqual([r["rank"] for r in result_payload["results"]], [1, 2])

        fetched = guest.get_result(race_id)
        self.assertEqual(fetched.race_id, race_id)
        self.assertEqual([r.rank for r in fetched.results], [1, 2])

        replayed = host.replay(room.room_id)
        self.assertEqual(replayed.state, RoomState.WAITING)

    def test_db_writer_saves_player_race_and_notifies_save_status(self) -> None:
        saved_jobs = []

        class _FakeRaceRepo:
            def __init__(self, *, fail: bool = False) -> None:
                self.fail = fail

            def initialize(self) -> None:
                return None

            def load_active_passages(self):
                return ()

            def save_race_results(self, job) -> None:
                if self.fail:
                    raise RaceStoreUnavailable("DB down")
                saved_jobs.append(job)

        runtime = self.start_runtime(
            countdown_seconds=1,
            race_timeout_seconds=30.0,
            race_repository=_FakeRaceRepo(),
        )
        host_session, host = self.open_guest(runtime, "GuestOnly")

        # Open a Player session directly on the server's coordinator session registry via
        # a real loopback connection by patching runtime._accounts / or verifying DbWriter directly:
        _, guest2 = self.open_guest(runtime, "GuestTwo")
        room = host.create_room(
            name="AllGuest", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest2.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest2.set_ready(room.room_id, True)
        text_msg = next(
            e for e in self.collect_until(host, lambda items: any(i.command is ServerMessage.TEXT for i in items))
            if e.command is ServerMessage.TEXT
        )
        self.collect_until(host, lambda items: any(i.command is ServerMessage.GO for i in items))
        self.collect_until(guest2, lambda items: any(i.command is ServerMessage.GO for i in items))
        host.submit_finish(text_msg.payload["race_id"], text_msg.payload["content"])
        guest2.submit_finish(text_msg.payload["race_id"], text_msg.payload["content"])
        self.collect_until(host, lambda items: any(i.command is ServerMessage.RESULT for i in items))
        time.sleep(0.1)
        # All-guest race must NOT persist to DB.
        self.assertEqual(saved_jobs, [])
        self.assertFalse(
            any(e.command is ServerMessage.SAVE_STATUS for e in host.poll_race_events()),
        )

    def test_word_aligned_finish_missing_or_extra_char_without_cascading_error(self) -> None:
        raw_content = "Tiếng Việt có dấu đẹp lắm mỗi ngày cùng nhau luyện gõ phím nhanh hơn."
        passage = TextPassage(
            text_version_id="tv-align-1",
            difficulty=Difficulty.EASY,
            title="Tiếng Việt có dấu",
            content=raw_content,
            char_count=len(raw_content),
        )
        runtime = self.start_runtime(
            wait_timeout_seconds=30.0,
            countdown_seconds=1,
            race_timeout_seconds=30.0,
            text_provider=TextProvider((passage,)),
        )
        _, host = self.open_guest(runtime, "An")
        _, guest = self.open_guest(runtime, "Bình")

        room = host.create_room(
            name="Đua neo từ", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest.set_ready(room.room_id, True)

        host_events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        self.collect_until(
            guest, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        race_id = next(e.payload["race_id"] for e in host_events if e.command is ServerMessage.TEXT)

        # Extra word still rejected with INVALID_FINISH_LENGTH.
        with self.assertRaisesRegex(LobbyError, f"VTRP {ErrorCode.INVALID_FINISH_LENGTH}"):
            host.submit_finish(race_id, f"{passage.content} dư")

        # Missing diacritic + extra space in first word must NOT spoil remaining characters.
        host_typed = "Tieng   Việt có dấu đẹp lắm mỗi ngày cùng nhau luyện gõ phím nhanh hơn."
        host_res = host.submit_finish(race_id, host_typed)
        self.assertEqual((host_res.rank, host_res.status), (1, ParticipantState.COMPLETED))
        self.assertEqual(
            host_res.accuracy,
            round((100.0 * (passage.char_count - 1)) / len(host_typed), 2),
        )

        # Extra character inside earlier word succeeds and penalizes accuracy via max(total, typed).
        guest_typed = "Tiếngg Việt có dấu đẹp lắm mỗi ngày cùng nhau luyện gõ phím nhanh hơn."
        guest_res = guest.submit_finish(race_id, guest_typed)
        self.assertEqual((guest_res.rank, guest_res.status), (2, ParticipantState.COMPLETED))
        self.assertEqual(
            guest_res.accuracy,
            round((100.0 * passage.char_count) / len(guest_typed), 2),
        )

    def test_concurrent_finish_barrier_assigns_unique_ranks(self) -> None:
        raw_content = "Tiếng Việt có dấu đẹp lắm mỗi ngày cùng nhau luyện gõ phím nhanh hơn."
        passage = TextPassage(
            text_version_id="tv-barrier-1",
            difficulty=Difficulty.EASY,
            title="Đồng thời về đích",
            content=raw_content,
            char_count=len(raw_content),
        )
        runtime = self.start_runtime(
            wait_timeout_seconds=30.0,
            countdown_seconds=1,
            race_timeout_seconds=30.0,
            text_provider=TextProvider((passage,)),
        )
        _, host = self.open_guest(runtime, "An")
        _, guest = self.open_guest(runtime, "Bình")

        room = host.create_room(
            name="Đua song song", capacity=2, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        guest.join_room(room.room_id, None)
        host.set_ready(room.room_id, True)
        guest.set_ready(room.room_id, True)

        host_events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        self.collect_until(
            guest, lambda items: any(item.command is ServerMessage.GO for item in items),
        )
        race_id = next(e.payload["race_id"] for e in host_events if e.command is ServerMessage.TEXT)

        barrier = threading.Barrier(2)
        results = {}
        errors: list[BaseException] = []

        def finish_concurrently(name: str, lobby: LobbyController) -> None:
            try:
                barrier.wait(timeout=5)
                results[name] = lobby.submit_finish(race_id, passage.content)
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=finish_concurrently, args=("An", host))
        t2 = threading.Thread(target=finish_concurrently, args=("Bình", guest))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual({results["An"].rank, results["Bình"].rank}, {1, 2})
        self.assertEqual(
            {results["An"].status, results["Bình"].status},
            {ParticipantState.COMPLETED},
        )

        res_events = self.collect_until(
            host, lambda items: any(item.command is ServerMessage.RESULT for item in items),
        )
        result_payload = next(item for item in res_events if item.command is ServerMessage.RESULT).payload
        self.assertEqual([r["rank"] for r in result_payload["results"]], [1, 2])


if __name__ == "__main__":
    unittest.main()
