"""Integration tests for Admin Portal commands and Player GET_PERFORMANCE."""

import threading
import time
import unittest
from queue import Queue
from unittest.mock import patch

from client.features.admin.controller import AdminController, AdminError
from client.features.auth.controller import AuthController
from client.features.lobby.controller import LobbyController, LobbyError
from client.features.ranking.controller import RankingController, RankingError
from client.network.client_session import ClientSession
from common.commands import ServerMessage
from common.enums import Difficulty, Role
from common.error_codes import ErrorCode
from server.config import ServerConfig
from server.repositories.account_repository import AccountCredentials
from server.repositories.race_repository import TextVersionConflictError
from server.runtime import ServerRuntime


class _InMemoryAdminAccountRepo:
    def __init__(self) -> None:
        self._next_id = 1
        self._by_username: dict[str, dict[str, object]] = {}

    def initialize(self) -> None:
        return None

    def username_exists(self, username: str) -> bool:
        return username.lower() in self._by_username

    def create_player(
        self, username: str, display_name: str, digest: bytes, salt: bytes, iterations: int,
        *, role: str = "PLAYER",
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
            "role": role,
            "status": "ACTIVE",
            "created_at": "2026-12-06T12:00:00Z",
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

    def find_credentials_by_id(self, account_id: int) -> AccountCredentials | None:
        for row in self._by_username.values():
            if row["player_id"] == account_id:
                return self.find_credentials(str(row["username"]))
        return None

    def list_accounts(self, *, page: int, page_size: int) -> dict[str, object]:
        rows = sorted(self._by_username.values(), key=lambda r: int(r["player_id"]))  # type: ignore[arg-type]
        offset = (page - 1) * page_size
        entries = [
            {
                "player_id": r["player_id"],
                "username": r["username"],
                "display_name": r["display_name"],
                "role": r["role"],
                "status": r["status"],
                "created_at": r["created_at"],
            }
            for r in rows[offset:offset + page_size]
        ]
        return {"page": page, "page_size": page_size, "total": len(rows), "entries": entries}

    def set_account_status(self, account_id: int, status: str) -> dict[str, object] | None:
        for row in self._by_username.values():
            if row["player_id"] == account_id:
                row["status"] = status
                return {
                    "player_id": row["player_id"],
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "role": row["role"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                }
        return None

    def account_stats(self) -> dict[str, int]:
        vals = list(self._by_username.values())
        return {
            "total_accounts": len(vals),
            "active_players": sum(1 for r in vals if r["role"] == "PLAYER" and r["status"] == "ACTIVE"),
            "locked_accounts": sum(1 for r in vals if r["status"] == "LOCKED"),
        }


class _InMemoryAdminRaceRepo:
    def __init__(self) -> None:
        self._texts: dict[str, dict[str, object]] = {}

    def initialize(self) -> None:
        return None

    def load_active_passages(self) -> tuple[object, ...]:
        return ()

    def save_race_results(self, _job: object) -> None:
        return None

    def get_performance(self, *, account_id: int, from_date: str, to_date: str) -> dict[str, object]:
        return {
            "from_date": from_date,
            "to_date": to_date,
            "total_races": 2,
            "completed_races": 2,
            "dnf_races": 0,
            "avg_wpm": 78.5,
            "best_wpm": 85.0,
            "avg_accuracy": 97.5,
            "daily_series": [{
                "date": from_date,
                "races": 2,
                "completed": 2,
                "avg_wpm": 78.5,
                "avg_accuracy": 97.5,
            }],
        }

    def list_texts(self, *, page: int, page_size: int, difficulty=None, status=None) -> dict[str, object]:
        items = list(self._texts.values())
        entries = [
            {
                "text_id": t["text_id"],
                "version": t["version"],
                "text_version_id": f"tv-{t['text_id']}-v{t['version']}",
                "title": t["title"],
                "difficulty": t["difficulty"],
                "char_count": t["char_count"],
                "status": t["status"],
                "created_at": "2026-12-06T12:00:00Z",
            }
            for t in items
        ]
        return {"page": page, "page_size": page_size, "total": len(entries), "entries": entries}

    def get_text(self, *, text_id: str, version: int) -> dict[str, object] | None:
        t = self._texts.get(text_id)
        if t is None or t["version"] != version:
            return None
        return {
            "text_id": text_id,
            "version": version,
            "text_version_id": f"tv-{text_id}-v{version}",
            "title": t["title"],
            "difficulty": t["difficulty"],
            "char_count": t["char_count"],
            "status": t["status"],
            "content": t["content"],
            "created_at": "2026-12-06T12:00:00Z",
        }

    def add_text(self, *, title: str, content: str, difficulty: Difficulty, created_by: int) -> dict[str, object]:
        text_id = f"text-{len(self._texts) + 1}"
        self._texts[text_id] = {
            "text_id": text_id,
            "version": 1,
            "title": title,
            "content": content,
            "difficulty": difficulty.value,
            "char_count": len(content),
            "status": "ACTIVE",
        }
        return {
            "text_id": text_id,
            "version": 1,
            "text_version_id": f"tv-{text_id}-v1",
            "title": title,
            "difficulty": difficulty.value,
            "char_count": len(content),
            "status": "ACTIVE",
            "created_at": "2026-12-06T12:00:00Z",
        }

    def update_text(
        self, *, text_id: str, expected_version: int, title: str, content: str,
        difficulty: Difficulty, created_by: int,
    ) -> dict[str, object] | None:
        t = self._texts.get(text_id)
        if t is None:
            return None
        if t["version"] != expected_version:
            raise TextVersionConflictError("Conflict")
        t["version"] = expected_version + 1
        t["title"] = title
        t["content"] = content
        t["difficulty"] = difficulty.value
        t["char_count"] = len(content)
        return {
            "text_id": text_id,
            "version": t["version"],
            "text_version_id": f"tv-{text_id}-v{t['version']}",
            "title": title,
            "difficulty": difficulty.value,
            "char_count": len(content),
            "status": t["status"],
            "created_at": "2026-12-06T12:00:00Z",
        }

    def set_text_status(self, *, text_id: str, status: str) -> dict[str, object] | None:
        t = self._texts.get(text_id)
        if t is None:
            return None
        t["status"] = status
        return {
            "text_id": text_id,
            "version": t["version"],
            "text_version_id": f"tv-{text_id}-v{t['version']}",
            "title": t["title"],
            "difficulty": t["difficulty"],
            "char_count": t["char_count"],
            "status": status,
            "created_at": "2026-12-06T12:00:00Z",
        }

    def business_stats(self) -> dict[str, int]:
        return {
            "total_texts": len(self._texts),
            "active_texts": sum(1 for t in self._texts.values() if t["status"] == "ACTIVE"),
            "total_races": 4,
            "total_solo_practices": 2,
        }


class TestAdminAndPerformanceFlow(unittest.TestCase):
    def _start_server(self) -> tuple[ServerRuntime, _InMemoryAdminAccountRepo]:
        runtimes: Queue[ServerRuntime | BaseException] = Queue(maxsize=1)
        accounts = _InMemoryAdminAccountRepo()
        race_repo = _InMemoryAdminRaceRepo()

        def supervise() -> None:
            try:
                config = ServerConfig("127.0.0.1", 0, 8, enable_guest=True, postgres_accounts=True)
                with patch("server.runtime.AccountRepository", return_value=accounts):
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
        return runtime, accounts

    def test_admin_portal_and_player_performance_end_to_end(self) -> None:
        runtime, accounts = self._start_server()
        host, port = runtime.network.server.bound_address

        # Create an admin and a regular player account.
        from server.business.auth.passwords import derive_password
        digest, salt, iterations = derive_password("AdminPass123!")
        accounts.create_player("trang_admin", "Trang Admin", digest, salt, iterations, role="ADMIN")

        player_session = ClientSession(host, port)
        player_session.connect()
        self.addCleanup(player_session.close)
        p_auth = AuthController(player_session)
        player_id = p_auth.register("player_a", "Player A", "PlayerPass123!")
        p_auth.login("player_a", "PlayerPass123!")

        # Player can query GET_PERFORMANCE but is FORBIDDEN from admin commands.
        perf = RankingController(player_session).get_performance(
            from_date="2026-12-01", to_date="2026-12-07",
        )
        self.assertEqual(perf.best_wpm, 85.0)
        with self.assertRaises(AdminError) as p_forbidden:
            AdminController(player_session).list_texts()
        self.assertEqual(p_forbidden.exception.code, ErrorCode.FORBIDDEN)

        # Admin connects & logs in.
        admin_session = ClientSession(host, port)
        admin_session.connect()
        self.addCleanup(admin_session.close)
        a_identity = AuthController(admin_session).login("trang_admin", "AdminPass123!")
        self.assertEqual(a_identity.role, Role.ADMIN)

        # Admin cannot enter lobby commands.
        with self.assertRaises(LobbyError) as a_forbidden:
            LobbyController(admin_session).list_rooms()
        self.assertEqual(a_forbidden.exception.code, ErrorCode.FORBIDDEN)

        admin = AdminController(admin_session)
        easy_text = "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát."
        created = admin.add_text(title="Bài 1", content=easy_text, difficulty=Difficulty.EASY)
        self.assertEqual(created.version, 1)

        listed = admin.list_texts()
        self.assertEqual(listed.total, 1)
        detail = admin.get_text(created.text_id, 1)
        self.assertEqual(detail.content, easy_text)

        updated = admin.update_text(
            text_id=created.text_id,
            expected_version=1,
            title="Bài 1 v2",
            content=easy_text,
            difficulty=Difficulty.EASY,
        )
        self.assertEqual(updated.version, 2)

        with self.assertRaises(AdminError) as conflict:
            admin.update_text(
                text_id=created.text_id,
                expected_version=1,
                title="Cũ",
                content=easy_text,
                difficulty=Difficulty.EASY,
            )
        self.assertEqual(conflict.exception.code, ErrorCode.TEXT_VERSION_CONFLICT)

        toggled = admin.set_text_status(text_id=created.text_id, status="INACTIVE")
        self.assertEqual(toggled.status, "INACTIVE")

        stats = admin.get_stats(section="ALL")
        assert stats.business is not None and stats.network is not None
        self.assertEqual(stats.business["total_texts"], 1)
        self.assertEqual(stats.network["authenticated_sessions"], 2)

        # Locking active player saves DB status and disconnects their active session.
        locked = admin.set_account_status(player_id=player_id, status="LOCKED")
        self.assertEqual(locked.status, "LOCKED")

        saw_ended = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            batch = player_session.poll()
            for item in batch.items:
                if getattr(item, "command", None) is ServerMessage.SESSION_ENDED:
                    saw_ended = True
            if batch.disconnected:
                break
            time.sleep(0.02)
        self.assertTrue(saw_ended or not player_session.is_ready)


if __name__ == "__main__":
    unittest.main()
