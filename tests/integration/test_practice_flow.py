"""Integration tests for Solo Practice over loopback TCP + ServerRuntime."""

import threading
import time
import unittest
from datetime import datetime
from queue import Queue
from unittest.mock import patch

from client.features.auth.controller import AuthController
from client.features.lobby.controller import LobbyController, LobbyError
from client.features.practice.controller import PracticeController, PracticeError
from client.network.client_session import ClientSession
from common.commands import ServerMessage
from common.enums import Difficulty, Role, RoomType
from common.error_codes import ErrorCode
from server.business.race.models import TextPassage
from server.business.race.text_provider import TextProvider
from server.config import ServerConfig
from server.persistence.jobs import PracticePersistenceJob
from server.runtime import ServerRuntime
from tests.integration.test_ranking_flow import _InMemoryAccountRepo


class _RecordingPracticeRaceRepo:
    def __init__(self) -> None:
        self.saved_jobs: list[PracticePersistenceJob] = []
        self.saved_event = threading.Event()
        self._lock = threading.Lock()

    def initialize(self) -> None:
        return None

    def load_active_passages(self) -> tuple[TextPassage, ...]:
        return ()

    def save_race_results(self, _job: object) -> None:
        return None

    def save_solo_result(self, job: PracticePersistenceJob) -> None:
        with self._lock:
            self.saved_jobs.append(job)
            self.saved_event.set()

    def get_practice_history(self, *, account_id: int, page: int = 1, page_size: int = 20) -> dict[str, object]:
        with self._lock:
            items = [job for job in self.saved_jobs if job.account_id == account_id]
        items.sort(key=lambda j: (j.finished_at, j.practice_id), reverse=True)
        offset = (page - 1) * page_size
        page_items = items[offset:offset + page_size]
        entries = []
        for job in page_items:
            total_chars = 10
            wpm = round((12_000_000_000.0 * job.correct_chars) / job.duration_ns, 2)
            accuracy = round((100.0 * job.correct_chars) / total_chars, 2)
            entries.append({
                "practice_id": job.practice_id,
                "title": "Mẫu solo",
                "difficulty": "EASY",
                "total_chars": total_chars,
                "correct_chars": job.correct_chars,
                "wpm": wpm,
                "accuracy": accuracy,
                "duration_ms": max(1, round(job.duration_ns / 1_000_000)),
                "started_at": job.started_at.isoformat().replace("+00:00", "Z"),
                "finished_at": job.finished_at.isoformat().replace("+00:00", "Z"),
            })
        return {"page": page, "page_size": page_size, "total": len(items), "entries": entries}

    def get_best_solo_ghosts(self, *, account_id: int, difficulty: Difficulty) -> dict[str, dict[str, object]]:
        with self._lock:
            items = [job for job in self.saved_jobs if job.account_id == account_id]
        total_chars = 81  # matches easy_text length in _start_server
        ghosts: dict[str, dict[str, object]] = {}
        for job in items:
            if difficulty is not Difficulty.EASY or job.text_version_id != "tv-easy-1":
                continue
            if job.correct_chars * 2 < total_chars:
                continue
            wpm = round((12_000_000_000.0 * job.correct_chars) / job.duration_ns, 2)
            accuracy = round((100.0 * job.correct_chars) / total_chars, 2)
            prev = ghosts.get(job.text_version_id)
            if prev is None or (job.correct_chars * int(prev["duration_ns"]) > int(prev["correct_chars"]) * job.duration_ns):
                ghosts[job.text_version_id] = {
                    "correct_chars": job.correct_chars,
                    "duration_ns": job.duration_ns,
                    "duration_ms": max(1, round(job.duration_ns / 1_000_000)),
                    "wpm": wpm,
                    "accuracy": accuracy,
                }
        return ghosts


def _collect_until(controller: PracticeController, command: ServerMessage, *, timeout: float = 5.0):
    collected = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = controller.poll_events()
        if events:
            collected.extend(events)
            for ev in events:
                if ev.command is command:
                    return collected
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {command.value}; got {[e.command.value for e in collected]}")


class TestPracticeFlow(unittest.TestCase):
    def _start_server(
        self, *, accounts=None, race_repo=None, countdown_seconds: int = 1, timeout_seconds: float = 10.0,
    ) -> ServerRuntime:
        runtimes: Queue[ServerRuntime | BaseException] = Queue(maxsize=1)
        easy_text = "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát."
        med_text = (
            "Tiếng Việt có hệ thống thanh điệu phong phú và giàu âm sắc, "
            "giúp diễn đạt tinh tế nhiều cung bậc cảm xúc khác nhau trong đời sống hằng ngày."
        )
        provider = TextProvider((
            TextPassage("tv-easy-1", Difficulty.EASY, easy_text, len(easy_text), "Mẫu solo"),
            TextPassage("tv-med-1", Difficulty.MEDIUM, med_text, len(med_text), "Mẫu vừa"),
        ))

        def supervise() -> None:
            try:
                config = ServerConfig(
                    "127.0.0.1", 0, 8,
                    enable_guest=True,
                    postgres_accounts=accounts is not None,
                )
                if accounts is not None:
                    with patch("server.runtime.AccountRepository", return_value=accounts):
                        runtime = ServerRuntime(
                            config,
                            text_provider=provider,
                            countdown_seconds=countdown_seconds,
                            race_timeout_seconds=timeout_seconds,
                            race_repository=race_repo,
                        )
                else:
                    runtime = ServerRuntime(
                        config,
                        text_provider=provider,
                        countdown_seconds=countdown_seconds,
                        race_timeout_seconds=timeout_seconds,
                        race_repository=race_repo,
                    )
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

    def test_player_solo_practice_saves_and_queries_history(self) -> None:
        accounts = _InMemoryAccountRepo()
        race_repo = _RecordingPracticeRaceRepo()
        runtime = self._start_server(accounts=accounts, race_repo=race_repo, countdown_seconds=1)
        host, port = runtime.network.server.bound_address

        session = ClientSession(host, port)
        session.connect()
        self.addCleanup(session.close)

        auth = AuthController(session)
        player_id = auth.register("huyen_user", "Huyền", "MatKhauManh123!")
        identity = auth.login("huyen_user", "MatKhauManh123!")
        self.assertEqual(identity.player_id, player_id)

        practice = PracticeController(session)
        lobby = LobbyController(session)

        started = practice.start(Difficulty.EASY)
        self.assertEqual(started.state, "COUNTDOWN")

        # Cannot create a multiplayer room while IN_PRACTICE.
        with self.assertRaises(LobbyError) as blocked:
            lobby.create_room(
                name="Blocked", capacity=4, room_type=RoomType.PUBLIC,
                difficulty=Difficulty.EASY, password=None,
            )
        self.assertEqual(blocked.exception.code, ErrorCode.INVALID_STATE)

        events = _collect_until(practice, ServerMessage.PRACTICE_GO, timeout=5.0)
        commands = [ev.command for ev in events]
        self.assertIn(ServerMessage.PRACTICE_TEXT, commands)
        self.assertIn(ServerMessage.PRACTICE_COUNTDOWN, commands)
        text_ev = next(ev for ev in events if ev.command is ServerMessage.PRACTICE_TEXT)

        result = practice.finish(started.practice_id, text_ev.payload["content"])
        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(result.accuracy, 100.0)
        self.assertTrue(result.saved)

        self.assertTrue(race_repo.saved_event.wait(3.0))
        history = practice.get_history()
        self.assertEqual(history.total, 1)
        self.assertEqual(history.entries[0].practice_id, started.practice_id)

        # Second run with Ghost enabled receives personal-best ghost and detects weak keys on finish.
        practice.clear_events()
        started2 = practice.start(Difficulty.EASY, with_ghost=True)
        events2 = _collect_until(practice, ServerMessage.PRACTICE_GO, timeout=5.0)
        text_ev2 = next(ev for ev in events2 if ev.command is ServerMessage.PRACTICE_TEXT)
        ghost = text_ev2.payload.get("ghost")
        self.assertIsNotNone(ghost)
        self.assertEqual(ghost["correct_chars"], result.correct_chars)
        self.assertGreater(ghost["wpm"], 0.0)

        mistyped = "Buoi" + text_ev2.payload["content"][4:]
        result2 = practice.finish(started2.practice_id, mistyped)
        self.assertIn(("ổ", 1), result2.mistakes)

        # Third run with Ghost disabled omits ghost payload.
        practice.clear_events()
        started3 = practice.start(Difficulty.EASY, with_ghost=False)
        events3 = _collect_until(practice, ServerMessage.PRACTICE_GO, timeout=5.0)
        text_ev3 = next(ev for ev in events3 if ev.command is ServerMessage.PRACTICE_TEXT)
        self.assertIsNone(text_ev3.payload.get("ghost"))
        practice.cancel(started3.practice_id)

    def test_guest_practice_cancel_and_timeout(self) -> None:
        accounts = _InMemoryAccountRepo()
        race_repo = _RecordingPracticeRaceRepo()
        runtime = self._start_server(
            accounts=accounts, race_repo=race_repo, countdown_seconds=1, timeout_seconds=0.25,
        )
        host, port = runtime.network.server.bound_address

        session = ClientSession(host, port)
        session.connect()
        self.addCleanup(session.close)

        identity = AuthController(session).enter_guest("KhachSolo")
        self.assertEqual(identity.role, Role.GUEST)

        practice = PracticeController(session)
        with self.assertRaises(PracticeError) as forbidden:
            practice.get_history()
        self.assertEqual(forbidden.exception.code, ErrorCode.FORBIDDEN)

        started = practice.start(Difficulty.MEDIUM)
        practice.cancel(started.practice_id)
        practice.clear_events()

        # Can immediately start another run and let it expire via PRACTICE_TIMEOUT.
        started2 = practice.start(Difficulty.EASY)
        _collect_until(practice, ServerMessage.PRACTICE_GO, timeout=4.0)
        _collect_until(practice, ServerMessage.PRACTICE_TIMEOUT, timeout=4.0)

        with self.assertRaises(PracticeError) as after_timeout:
            practice.finish(
                started2.practice_id,
                "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát.",
            )
        self.assertIn(
            after_timeout.exception.code,
            (ErrorCode.INVALID_STATE, ErrorCode.PRACTICE_ALREADY_FINISHED),
        )
        self.assertEqual(len(race_repo.saved_jobs), 0)

    def test_guest_ram_ghost_benchmark_without_database(self) -> None:
        runtime = self._start_server(accounts=None, race_repo=None, countdown_seconds=1, timeout_seconds=10.0)
        host, port = runtime.network.server.bound_address

        session = ClientSession(host, port)
        session.connect()
        self.addCleanup(session.close)

        AuthController(session).enter_guest("KhachGhost")
        practice = PracticeController(session)

        started1 = practice.start(Difficulty.EASY, with_ghost=True)
        events1 = _collect_until(practice, ServerMessage.PRACTICE_GO, timeout=5.0)
        text_ev1 = next(ev for ev in events1 if ev.command is ServerMessage.PRACTICE_TEXT)
        self.assertIsNone(text_ev1.payload.get("ghost"))

        content1 = str(text_ev1.payload["content"])
        res1 = practice.finish(started1.practice_id, content1)
        self.assertFalse(res1.saved)
        self.assertEqual(res1.mistakes, ())

        practice.clear_events()
        started2 = practice.start(Difficulty.EASY, with_ghost=True)
        events2 = _collect_until(practice, ServerMessage.PRACTICE_GO, timeout=5.0)
        text_ev2 = next(ev for ev in events2 if ev.command is ServerMessage.PRACTICE_TEXT)
        ghost2 = text_ev2.payload.get("ghost")
        self.assertIsNotNone(ghost2)
        self.assertIn("KhachGhost", ghost2["name"])
        practice.cancel(started2.practice_id)


if __name__ == "__main__":
    unittest.main()
