"""Integration tests for GET_LEADERBOARD, GET_RECORDS, GET_HISTORY, GET_RACE_DETAIL, and GET_PROFILE."""

import threading
import unittest
from queue import Queue
from unittest.mock import patch

from client.features.auth.controller import AuthController, AuthError
from client.features.lobby.controller import LobbyController
from client.features.ranking.controller import RankingController, RankingError
from client.network.client_session import ClientSession
from common.enums import Difficulty, ParticipantState, Role, RoomType
from common.error_codes import ErrorCode
from server.config import ServerConfig
from server.repositories.account_repository import AccountCredentials
from server.runtime import ServerRuntime


class _InMemoryAccountRepo:
    def __init__(self) -> None:
        self._next_id = 1
        self._by_username: dict[str, dict[str, object]] = {}

    def initialize(self) -> None:
        return None

    def username_exists(self, username: str) -> bool:
        return username.lower() in self._by_username

    def create_player(
        self, username: str, display_name: str, digest: bytes, salt: bytes, iterations: int,
    ) -> int | None:
        key = username.lower()
        if key in self._by_username:
            return None
        account_id = self._next_id
        self._next_id += 1
        self._by_username[key] = {
            "player_id": account_id,
            "username": key,
            "display_name": display_name,
            "password_hash": digest,
            "password_salt": salt,
            "password_iterations": iterations,
            "role": "PLAYER",
            "status": "ACTIVE",
        }
        return account_id

    def find_credentials(self, username: str) -> AccountCredentials | None:
        row = self._by_username.get(username.lower())
        if row is None:
            return None
        return AccountCredentials(
            player_id=int(row["player_id"]),  # type: ignore[arg-type]
            display_name=str(row["display_name"]),
            password_hash=bytes(row["password_hash"]),  # type: ignore[arg-type]
            password_salt=bytes(row["password_salt"]),  # type: ignore[arg-type]
            password_iterations=int(row["password_iterations"]),  # type: ignore[arg-type]
            role=str(row["role"]),
            status=str(row["status"]),
        )

    def find_profile(self, account_id: int) -> dict[str, object] | None:
        for row in self._by_username.values():
            if row["player_id"] == account_id:
                return {
                    "player_id": account_id,
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "role": row["role"],
                }
        return None

    def find_credentials_by_id(self, account_id: int) -> AccountCredentials | None:
        for row in self._by_username.values():
            if row["player_id"] == account_id:
                return AccountCredentials(
                    player_id=account_id,
                    display_name=str(row["display_name"]),
                    password_hash=bytes(row["password_hash"]),  # type: ignore[arg-type]
                    password_salt=bytes(row["password_salt"]),  # type: ignore[arg-type]
                    password_iterations=int(row["password_iterations"]),  # type: ignore[arg-type]
                    role=str(row["role"]),
                    status=str(row["status"]),
                )
        return None

    def update_display_name(self, account_id: int, display_name: str) -> dict[str, object] | None:
        for row in self._by_username.values():
            if row["player_id"] == account_id:
                row["display_name"] = display_name
                return {
                    "player_id": account_id,
                    "username": row["username"],
                    "display_name": display_name,
                    "role": row["role"],
                }
        return None

    def update_password(
        self, account_id: int, password_hash: bytes, password_salt: bytes, password_iterations: int,
    ) -> bool:
        for row in self._by_username.values():
            if row["player_id"] == account_id:
                row["password_hash"] = password_hash
                row["password_salt"] = password_salt
                row["password_iterations"] = password_iterations
                return True
        return False


class _StubRaceRepo:
    def initialize(self) -> None:
        return None

    def load_active_passages(self) -> list[object]:
        return []

    def save_race_results(self, job: object) -> None:
        return None

    def get_weekly_leaderboard(self, *, week_start: str, page: int = 1, page_size: int = 20) -> dict[str, object]:
        return {
            "week_start": week_start,
            "week_end_exclusive": "2026-12-14",
            "page": page,
            "page_size": page_size,
            "total": 1,
            "entries": [{
                "rank": 1,
                "player_id": 1,
                "display_name": "Nguyễn An",
                "race_id": "race-100",
                "wpm": 91.5,
                "accuracy": 98.2,
            }],
        }

    def get_personal_records(self, *, account_id: int, difficulty: Difficulty | None = None) -> dict[str, object]:
        hard_rec = {
            "race_id": "race-100",
            "difficulty": "HARD",
            "title": "Đoạn thử thách",
            "wpm": 91.5,
            "accuracy": 98.2,
            "duration_ms": 22000,
            "finished_at": "2026-12-06T12:00:00Z",
        }
        easy_rec = {
            "race_id": "race-099",
            "difficulty": "EASY",
            "title": "Khởi động",
            "wpm": 76.0,
            "accuracy": 99.0,
            "duration_ms": 18000,
            "finished_at": "2026-12-06T11:00:00Z",
        }
        if difficulty is Difficulty.EASY:
            return {
                "best_wpm": easy_rec,
                "records_by_difficulty": {"EASY": easy_rec, "MEDIUM": None, "HARD": None},
            }
        return {
            "best_wpm": hard_rec,
            "records_by_difficulty": {"EASY": easy_rec, "MEDIUM": None, "HARD": hard_rec},
        }

    def get_history(
        self, *, account_id: int, page: int = 1, page_size: int = 20, status: str | None = None,
    ) -> dict[str, object]:
        entries = [
            {
                "race_id": "race-100",
                "title": "Đoạn thử thách",
                "difficulty": "HARD",
                "status": "COMPLETED",
                "rank": 1,
                "wpm": 91.5,
                "accuracy": 98.2,
                "duration_ms": 22000,
                "ended_at": "2026-12-06T12:00:00Z",
                "dnf_reason": None,
            },
            {
                "race_id": "race-098",
                "title": "Đoạn bỏ dở",
                "difficulty": "MEDIUM",
                "status": "DNF",
                "rank": None,
                "wpm": None,
                "accuracy": None,
                "duration_ms": None,
                "ended_at": "2026-12-06T10:00:00Z",
                "dnf_reason": "LEFT",
            },
        ]
        if status is not None:
            entries = [e for e in entries if e["status"] == status]
        return {"page": page, "page_size": page_size, "total": len(entries), "entries": entries}

    def get_race_detail(self, *, account_id: int, race_id: str) -> dict[str, object] | None:
        if race_id != "race-100":
            return None
        return {
            "race_id": "race-100",
            "text_version_id": "tv-hard-1",
            "title": "Đoạn thử thách",
            "difficulty": "HARD",
            "total_chars": 168,
            "participant_count": 3,
            "started_at": "2026-12-06T11:59:38Z",
            "ended_at": "2026-12-06T12:00:00Z",
            "end_reason": "ALL_FINISHED",
            "status": "COMPLETED",
            "rank": 1,
            "correct_chars": 168,
            "wpm": 91.5,
            "accuracy": 98.2,
            "duration_ms": 22000,
            "finished_at": "2026-12-06T12:00:00Z",
            "dnf_reason": None,
        }


class TestRankingFlow(unittest.TestCase):
    def _start_server(self, *, postgres_accounts: bool, accounts=None, race_repo=None) -> ServerRuntime:
        runtimes: Queue[ServerRuntime | BaseException] = Queue(maxsize=1)

        def supervise() -> None:
            try:
                config = ServerConfig(
                    "127.0.0.1", 0, 8,
                    enable_guest=True,
                    postgres_accounts=postgres_accounts,
                )
                if accounts is not None:
                    with patch("server.runtime.AccountRepository", return_value=accounts):
                        runtime = ServerRuntime(config, race_repository=race_repo)
                else:
                    runtime = ServerRuntime(config, race_repository=race_repo)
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

    def test_guest_leaderboard_and_forbidden_player_queries(self) -> None:
        runtime = self._start_server(postgres_accounts=True, accounts=_InMemoryAccountRepo(), race_repo=_StubRaceRepo())
        host, port = runtime.network.server.bound_address
        session = ClientSession(host, port)
        session.connect()
        self.addCleanup(session.close)

        auth = AuthController(session)
        identity = auth.enter_guest("KhachTest")
        self.assertEqual(identity.role, Role.GUEST)

        ranking = RankingController(session)
        board = ranking.get_leaderboard(week_start="2026-12-07")
        self.assertEqual(board.total, 1)
        self.assertEqual(board.entries[0].display_name, "Nguyễn An")

        for call in (
            ranking.get_records,
            ranking.get_history,
            lambda: ranking.get_race_detail("race-100"),
            ranking.get_profile,
            lambda: ranking.update_profile("New Name"),
            lambda: ranking.change_password("old1", "new2"),
        ):
            with self.assertRaises(RankingError) as ctx:
                call()
            self.assertEqual(ctx.exception.code, ErrorCode.FORBIDDEN)

    def test_player_can_query_leaderboard_records_history_detail_and_profile(self) -> None:
        runtime = self._start_server(postgres_accounts=True, accounts=_InMemoryAccountRepo(), race_repo=_StubRaceRepo())
        host, port = runtime.network.server.bound_address
        session = ClientSession(host, port)
        session.connect()
        self.addCleanup(session.close)

        auth = AuthController(session)
        player_id = auth.register("an_user", "Nguyễn An", "MatKhauManh123!")
        identity = auth.login("an_user", "MatKhauManh123!")
        self.assertEqual(identity.player_id, player_id)
        self.assertEqual(identity.role, Role.PLAYER)

        ranking = RankingController(session)

        board = ranking.get_leaderboard(week_start="2026-12-07", page=1, page_size=20)
        self.assertEqual(board.entries[0].wpm, 91.5)

        records = ranking.get_records()
        assert records.best_wpm is not None
        self.assertEqual(records.best_wpm.wpm, 91.5)
        assert records.records_by_difficulty[Difficulty.EASY] is not None
        self.assertEqual(records.records_by_difficulty[Difficulty.EASY].race_id, "race-099")

        filtered_records = ranking.get_records(difficulty=Difficulty.EASY)
        assert filtered_records.best_wpm is not None
        self.assertEqual(filtered_records.best_wpm.difficulty, Difficulty.EASY)

        history = ranking.get_history()
        self.assertEqual(history.total, 2)
        self.assertEqual(history.entries[0].status, ParticipantState.COMPLETED)

        dnf_only = ranking.get_history(status=ParticipantState.DNF)
        self.assertEqual(dnf_only.total, 1)
        self.assertEqual(dnf_only.entries[0].dnf_reason, "LEFT")

        detail = ranking.get_race_detail("race-100")
        self.assertEqual(detail.total_chars, 168)
        self.assertEqual(detail.end_reason, "ALL_FINISHED")

        with self.assertRaises(RankingError) as missing_ctx:
            ranking.get_race_detail("unknown-race")
        self.assertEqual(missing_ctx.exception.code, ErrorCode.RESULT_NOT_FOUND)

        profile = ranking.get_profile()
        self.assertEqual(profile.player_id, player_id)
        self.assertEqual(profile.username, "an_user")
        self.assertEqual(profile.display_name, "Nguyễn An")
        self.assertEqual(profile.role, Role.PLAYER)

        updated = ranking.update_profile("An Đổi Tên")
        self.assertEqual(updated.display_name, "An Đổi Tên")
        self.assertEqual(ranking.get_profile().display_name, "An Đổi Tên")

        lobby = LobbyController(session)
        room = lobby.create_room(
            name="Phòng test",
            capacity=4,
            room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY,
            password=None,
        )
        self.assertEqual(room.members[0].name, "An Đổi Tên")
        lobby.leave_room(room.room_id)

        with self.assertRaises(RankingError) as wrong_pw:
            ranking.change_password("SaiMatKhau!", "MatKhauMoi456!")
        self.assertEqual(wrong_pw.exception.code, ErrorCode.INVALID_CREDENTIALS)

        ranking.change_password("MatKhauManh123!", "MatKhauMoi456!")
        auth.logout()

        with self.assertRaises(AuthError) as old_login:
            auth.login("an_user", "MatKhauManh123!")
        self.assertIn(str(ErrorCode.INVALID_CREDENTIALS.value), str(old_login.exception))

        new_identity = auth.login("an_user", "MatKhauMoi456!")
        self.assertEqual(new_identity.display_name, "An Đổi Tên")

    def test_guest_leaderboard_without_database_returns_empty_page(self) -> None:
        runtime = self._start_server(postgres_accounts=False, accounts=None, race_repo=None)
        host, port = runtime.network.server.bound_address
        session = ClientSession(host, port)
        session.connect()
        self.addCleanup(session.close)

        AuthController(session).enter_guest("GuestOffline")
        board = RankingController(session).get_leaderboard(week_start="2026-12-07")
        self.assertEqual(board.total, 0)
        self.assertEqual(board.entries, ())


if __name__ == "__main__":
    unittest.main()
