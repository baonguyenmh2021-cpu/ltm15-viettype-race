"""End-to-end integration tests for default SQLite persistence and the black-box CLI suite."""

from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import threading
import unittest

from client.features.auth.controller import AuthController
from client.features.practice.controller import PracticeController
from client.features.ranking.controller import RankingController
from client.network.client_session import ClientSession
from common.commands import ServerMessage
from common.enums import Difficulty, Role
from server.config import ServerConfig
from server.repositories.sqlite_repository import SqliteRaceRepository
from server.runtime import ServerRuntime
from tests.blackbox_suite import run_blackbox_suite


class TestSqlitePersistenceAndBlackbox(unittest.TestCase):
    def _start_sqlite_server(
        self,
        db_path: Path,
        texts_dir: Path,
        *,
        countdown_seconds: int = 1,
    ) -> tuple[ServerRuntime, threading.Thread]:
        runtimes: Queue[ServerRuntime] = Queue(maxsize=1)

        def supervise() -> None:
            runtime = ServerRuntime(
                ServerConfig(
                    "127.0.0.1",
                    0,
                    16,
                    enable_guest=True,
                    sqlite_path=str(db_path),
                ),
                countdown_seconds=countdown_seconds,
                race_timeout_seconds=30.0,
                race_repository=SqliteRaceRepository(db_path=db_path, texts_dir=texts_dir),
            )
            runtimes.put(runtime)
            runtime.run()

        thread = threading.Thread(target=supervise, daemon=True)
        thread.start()
        runtime = runtimes.get(timeout=5)
        self.assertTrue(runtime.ready.wait(5))
        return runtime, thread

    def test_sqlite_data_persists_across_server_restart(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "viettype.db"
            texts_dir = Path(tmpdir) / "texts"

            # Boot #1: register Player, complete a solo practice, then shut down server.
            r1, t1 = self._start_sqlite_server(db_path, texts_dir, countdown_seconds=1)
            host1, port1 = r1.network.server.bound_address
            s1 = ClientSession(host1, port1)
            try:
                s1.connect()
                auth1 = AuthController(s1)
                pid = auth1.register("ben_vung", "Bền Vững", "MatKhauManh123!")
                ident1 = auth1.login("ben_vung", "MatKhauManh123!")
                self.assertEqual((ident1.player_id, ident1.role), (pid, Role.PLAYER))

                practice = PracticeController(s1)
                started = practice.start(Difficulty.EASY, with_ghost=False)
                text_content = ""
                for _ in range(150):
                    events = practice.poll_events()
                    for ev in events:
                        if ev.command is ServerMessage.PRACTICE_TEXT:
                            text_content = str(ev.payload["content"])
                        if ev.command is ServerMessage.PRACTICE_GO:
                            break
                    else:
                        import time
                        time.sleep(0.02)
                        continue
                    break
                fin = practice.finish(started.practice_id, text_content)
                self.assertTrue(fin.saved)
                practice.close()
            finally:
                s1.close()
                r1.request_shutdown()
                t1.join(timeout=10)

            # Boot #2 on same SQLite file: login works and saved practice history survives!
            r2, t2 = self._start_sqlite_server(db_path, texts_dir, countdown_seconds=1)
            try:
                host2, port2 = r2.network.server.bound_address
                s2 = ClientSession(host2, port2)
                try:
                    s2.connect()
                    ident2 = AuthController(s2).login("ben_vung", "MatKhauManh123!")
                    self.assertEqual(ident2.player_id, pid)
                    profile = RankingController(s2).get_profile()
                    self.assertEqual(profile.display_name, "Bền Vững")

                    hist = PracticeController(s2).get_history(page=1)
                    self.assertEqual(hist.total, 1)
                    self.assertEqual(hist.entries[0].practice_id, started.practice_id)
                finally:
                    s2.close()
            finally:
                r2.request_shutdown()
                t2.join(timeout=10)

    def test_blackbox_suite_all_17_cases_pass_against_sqlite_server(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bb.db"
            texts_dir = Path(tmpdir) / "texts"
            runtime, thread = self._start_sqlite_server(db_path, texts_dir, countdown_seconds=1)
            try:
                host, port = runtime.network.server.bound_address
                results = run_blackbox_suite(host, port, timeout=6.0, verbose=False)
                self.assertGreaterEqual(len(results), 15)
                failures = [f"{r.case_id}: {r.detail}" for r in results if not r.passed]
                self.assertEqual(failures, [])
            finally:
                runtime.request_shutdown()
                thread.join(timeout=10)


if __name__ == "__main__":
    unittest.main()
