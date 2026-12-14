"""Unit tests for pure-stdlib SQLite account and race repositories."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import unittest
from uuid import uuid4

from common.enums import Difficulty, ParticipantState
from server.persistence.jobs import (
    PlayerResultRecord,
    PracticePersistenceJob,
    RacePersistenceJob,
)
from server.repositories._shared import ChecksumMismatchError, TextVersionConflictError
from server.repositories.sqlite_repository import (
    SqliteAccountRepository,
    SqliteRaceRepository,
)


class TestSqliteRepositories(unittest.TestCase):
    def test_account_lifecycle_and_admin_queries(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            repo = SqliteAccountRepository(db_path=db_path)
            repo.initialize()

            self.assertFalse(repo.username_exists("an_user"))
            h1, s1 = os.urandom(32), os.urandom(16)
            p1 = repo.create_player("an_user", "An Nguyễn", h1, s1, 600_000)
            self.assertIsNotNone(p1)
            self.assertTrue(repo.username_exists("an_user"))
            # Duplicate username returns None via ON CONFLICT DO NOTHING.
            self.assertIsNone(repo.create_player("an_user", "An 2", h1, s1, 600_000))

            creds = repo.find_credentials("an_user")
            self.assertIsNotNone(creds)
            self.assertEqual((creds.player_id, creds.display_name, creds.role, creds.status),
                             (p1, "An Nguyễn", "PLAYER", "ACTIVE"))
            self.assertEqual(creds.password_hash, h1)
            self.assertEqual(creds.password_salt, s1)

            profile = repo.find_profile(p1)
            self.assertEqual(profile["display_name"], "An Nguyễn")

            updated = repo.update_display_name(p1, "An Đổi Tên")
            self.assertEqual(updated["display_name"], "An Đổi Tên")

            h2, s2 = os.urandom(32), os.urandom(16)
            self.assertTrue(repo.update_password(p1, h2, s2, 600_000))
            creds2 = repo.find_credentials_by_id(p1)
            self.assertEqual(creds2.password_hash, h2)

            locked = repo.set_account_status(p1, "LOCKED")
            self.assertEqual(locked["status"], "LOCKED")
            listed = repo.list_accounts(page=1, page_size=20)
            self.assertEqual(listed["total"], 1)
            self.assertEqual(repo.account_stats(), {
                "total_accounts": 1,
                "active_players": 0,
                "locked_accounts": 1,
            })

            # Persists across a fresh repository instance (simulating server restart).
            repo_restarted = SqliteAccountRepository(db_path=db_path)
            creds_restarted = repo_restarted.find_credentials("an_user")
            self.assertIsNotNone(creds_restarted)
            self.assertEqual(creds_restarted.display_name, "An Đổi Tên")

    def test_race_solo_admin_and_restart_persistence(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            texts_dir = Path(tmpdir) / "texts"
            acc_repo = SqliteAccountRepository(db_path=db_path)
            race_repo = SqliteRaceRepository(db_path=db_path, texts_dir=texts_dir)
            acc_repo.initialize()
            race_repo.initialize()

            passages = race_repo.load_active_passages()
            self.assertGreaterEqual(len(passages), 3)
            easy = next(p for p in passages if p.difficulty is Difficulty.EASY)

            p1 = acc_repo.create_player("pl_one", "Một", os.urandom(32), os.urandom(16), 600_000)
            p2 = acc_repo.create_player("pl_two", "Hai", os.urandom(32), os.urandom(16), 600_000)
            self.assertIsNotNone(p1)
            self.assertIsNotNone(p2)

            started = datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC)
            fin1 = started + timedelta(seconds=10)
            fin2 = started + timedelta(seconds=20)
            race_id = str(uuid4())
            job = RacePersistenceJob(
                job_id="job-race-1",
                race_id=race_id,
                text_version_id=easy.text_version_id,
                started_at=started,
                ended_at=fin2,
                participant_count=2,
                end_reason="ALL_TERMINAL",
                player_results=(
                    PlayerResultRecord(
                        "sess-1", p1, ParticipantState.COMPLETED, 1,
                        easy.char_count, 10_000_000_000, fin1, None,
                    ),
                    PlayerResultRecord(
                        "sess-2", p2, ParticipantState.DNF, None,
                        None, None, None, "DISCONNECTED",
                    ),
                ),
                player_session_ids=("sess-1", "sess-2"),
            )
            race_repo.save_race_results(job)
            # Idempotent replay on same race_id must not fail or duplicate.
            race_repo.save_race_results(job)

            board = race_repo.get_weekly_leaderboard(week_start="2026-12-14", page=1, page_size=20)
            self.assertEqual(board["total"], 1)
            self.assertEqual(board["entries"][0]["player_id"], p1)

            empty_page = race_repo.get_weekly_leaderboard(week_start="2026-12-14", page=2, page_size=20)
            self.assertEqual(empty_page["total"], 1)
            self.assertEqual(empty_page["entries"], [])

            records = race_repo.get_personal_records(account_id=p1)
            self.assertIsNotNone(records["best_wpm"])
            self.assertEqual(records["best_wpm"]["race_id"], race_id)

            hist2 = race_repo.get_history(account_id=p2, page=1, page_size=20, status="DNF")
            self.assertEqual(hist2["total"], 1)
            self.assertEqual(hist2["entries"][0]["dnf_reason"], "DISCONNECTED")

            detail = race_repo.get_race_detail(account_id=p1, race_id=race_id)
            self.assertEqual(detail["rank"], 1)

            perf = race_repo.get_performance(account_id=p1, from_date="2026-12-14", to_date="2026-12-14")
            self.assertEqual(perf["total_races"], 1)
            self.assertEqual(perf["completed_races"], 1)

            # Solo Practice persistence + Ghost selection.
            solo_id = str(uuid4())
            race_repo.save_solo_result(PracticePersistenceJob(
                job_id="job-solo-1",
                practice_id=solo_id,
                account_id=p1,
                text_version_id=easy.text_version_id,
                correct_chars=easy.char_count,
                duration_ns=8_000_000_000,
                started_at=started,
                finished_at=fin1,
                session_id="sess-1",
            ))
            ghosts = race_repo.get_best_solo_ghosts(account_id=p1, difficulty=Difficulty.EASY)
            self.assertIn(easy.text_version_id, ghosts)
            solo_hist = race_repo.get_practice_history(account_id=p1, page=1, page_size=10)
            self.assertEqual(solo_hist["total"], 1)

            # Admin text CRUD + optimistic version lock + SHA-256 verification.
            valid_easy = "Gõ phím tiếng Việt mỗi ngày giúp tăng tốc độ đánh máy."
            created = race_repo.add_text(
                title="Bài mới", content=valid_easy, difficulty=Difficulty.EASY, created_by=p1,
            )
            self.assertEqual(created["version"], 1)
            fetched = race_repo.get_text(text_id=created["text_id"], version=1)
            self.assertEqual(fetched["content"], valid_easy)

            updated_easy = "Gõ phím tiếng Việt mỗi ngày giúp tăng độ chính xác rõ rệt."
            v2 = race_repo.update_text(
                text_id=created["text_id"], expected_version=1, title="Bài mới v2",
                content=updated_easy, difficulty=Difficulty.EASY, created_by=p1,
            )
            self.assertEqual(v2["version"], 2)
            with self.assertRaises(TextVersionConflictError):
                race_repo.update_text(
                    text_id=created["text_id"], expected_version=1, title="Cũ",
                    content=updated_easy, difficulty=Difficulty.EASY, created_by=p1,
                )

            toggled = race_repo.set_text_status(text_id=created["text_id"], status="INACTIVE")
            self.assertEqual(toggled["status"], "INACTIVE")
            texts_page = race_repo.list_texts(page=1, page_size=20, status="INACTIVE")
            self.assertEqual(texts_page["total"], 1)

            # Verify checksum mismatch raises ChecksumMismatchError.
            (texts_dir / f"{v2['text_version_id']}.txt").write_text("tampered", encoding="utf-8")
            with self.assertRaises(ChecksumMismatchError):
                race_repo.get_text(text_id=created["text_id"], version=2)

            stats = race_repo.business_stats()
            self.assertEqual(stats["total_races"], 1)
            self.assertEqual(stats["total_solo_practices"], 1)


if __name__ == "__main__":
    unittest.main()
