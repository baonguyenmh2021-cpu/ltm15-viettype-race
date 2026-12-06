"""Unit tests for AdminController, AdminView, RankingController.get_performance, and PerformanceView."""

import gc
import tkinter as tk
from types import SimpleNamespace
import unittest

from client.features.admin.controller import (
    AdminController,
    AdminError,
    ManagedAccountPage,
    ManagedAccountSummary,
    ManagedTextDetail,
    ManagedTextPage,
    ManagedTextSummary,
    SystemStats,
)
from client.features.admin.view import AdminView
from client.features.ranking.controller import (
    DailyPerformancePoint,
    PerformanceSummary,
    RankingController,
)
from client.features.ranking.performance_view import PerformanceView
from client.network.request_tracker import PendingRequest, RequestResult, RequestStatus
from common.commands import ClientCommand
from common.enums import Difficulty, Role
from common.error_codes import ErrorCode


class _FakeSession:
    def __init__(self, status: RequestStatus, *, data=None, code=None) -> None:
        self.is_ready = True
        self.sent: list[tuple[ClientCommand, dict[str, object]]] = []
        self._status = status
        self._data = data
        self._code = code
        self._last_request: PendingRequest | None = None

    def send_request(self, command: ClientCommand, payload: dict[str, object]) -> PendingRequest:
        self.sent.append((command, payload))
        self._last_request = PendingRequest("req-1", command, 0.0, 10.0)
        return self._last_request

    def poll(self) -> SimpleNamespace:
        assert self._last_request is not None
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
        return SimpleNamespace(disconnected=False, items=(result,))


class TestAdminAndPerformanceControllers(unittest.TestCase):
    def test_ranking_get_performance_parses_summary_and_series(self) -> None:
        session = _FakeSession(
            RequestStatus.OK,
            data={
                "from_date": "2026-12-01",
                "to_date": "2026-12-07",
                "total_races": 4,
                "completed_races": 3,
                "dnf_races": 1,
                "avg_wpm": 81.25,
                "best_wpm": 92.0,
                "avg_accuracy": 96.5,
                "daily_series": [{
                    "date": "2026-12-06",
                    "races": 4,
                    "completed": 3,
                    "avg_wpm": 81.25,
                    "avg_accuracy": 96.5,
                }],
            },
        )
        summary = RankingController(session).get_performance(  # type: ignore[arg-type]
            from_date="2026-12-01", to_date="2026-12-07",
        )
        self.assertEqual(summary.completed_races, 3)
        self.assertEqual(summary.best_wpm, 92.0)
        self.assertEqual(summary.daily_series[0].date, "2026-12-06")

    def test_admin_controller_text_account_and_stats(self) -> None:
        text_row = {
            "text_id": "t-1",
            "version": 1,
            "text_version_id": "tv-1",
            "title": "Bài 1",
            "difficulty": "EASY",
            "char_count": 72,
            "status": "ACTIVE",
            "created_at": "2026-12-06T12:00:00Z",
        }
        admin = AdminController(_FakeSession(  # type: ignore[arg-type]
            RequestStatus.OK,
            data={"page": 1, "page_size": 20, "total": 1, "entries": [text_row]},
        ))
        page = admin.list_texts()
        self.assertEqual(page.total, 1)
        self.assertEqual(page.entries[0].difficulty, Difficulty.EASY)

        detail_admin = AdminController(_FakeSession(  # type: ignore[arg-type]
            RequestStatus.OK,
            data={**text_row, "content": "Nội dung bài một."},
        ))
        detail = detail_admin.get_text("t-1", 1)
        self.assertEqual(detail.content, "Nội dung bài một.")

        stats_admin = AdminController(_FakeSession(  # type: ignore[arg-type]
            RequestStatus.OK,
            data={
                "section": "ALL",
                "business": {"total_accounts": 5, "total_texts": 9},
                "network": {"connected_clients": 2, "active_rooms": 1},
            },
        ))
        stats = stats_admin.get_stats(section="ALL")
        assert stats.business is not None and stats.network is not None
        self.assertEqual(stats.business["total_texts"], 9)
        self.assertEqual(stats.network["active_rooms"], 1)

        err_admin = AdminController(_FakeSession(RequestStatus.ERR, code=ErrorCode.TEXT_VERSION_CONFLICT))  # type: ignore[arg-type]
        with self.assertRaises(AdminError) as ctx:
            err_admin.update_text(
                text_id="t-1", expected_version=1, title="A", content="B", difficulty=Difficulty.EASY,
            )
        self.assertEqual(ctx.exception.code, ErrorCode.TEXT_VERSION_CONFLICT)


class _StubPerfController:
    def get_performance(self, *, from_date: str, to_date: str) -> PerformanceSummary:
        return PerformanceSummary(
            from_date=from_date,
            to_date=to_date,
            total_races=2,
            completed_races=2,
            dnf_races=0,
            avg_wpm=80.0,
            best_wpm=88.0,
            avg_accuracy=97.0,
            daily_series=(DailyPerformancePoint("2026-12-06", 2, 2, 80.0, 97.0),),
        )


class _StubAdminController:
    def list_texts(self, *, page: int = 1, page_size: int = 20) -> ManagedTextPage:
        return ManagedTextPage(
            page=page,
            page_size=page_size,
            total=1,
            entries=(
                ManagedTextSummary(
                    "t-1", 1, "tv-1", "Bài mẫu", Difficulty.EASY, 75, "ACTIVE", "2026-12-06T12:00:00Z",
                ),
            ),
        )

    def list_accounts(self, *, page: int = 1, page_size: int = 20) -> ManagedAccountPage:
        return ManagedAccountPage(
            page=page,
            page_size=page_size,
            total=1,
            entries=(
                ManagedAccountSummary(2, "player1", "Player One", Role.PLAYER, "ACTIVE", "2026-12-06T10:00:00Z"),
            ),
        )

    def get_stats(self, *, section: str = "ALL") -> SystemStats:
        return SystemStats(
            section=section,
            business={
                "total_accounts": 3, "active_players": 2, "locked_accounts": 0,
                "total_texts": 9, "active_texts": 9, "total_races": 4, "total_solo_practices": 2,
            },
            network={
                "connected_clients": 1, "authenticated_sessions": 1,
                "active_rooms": 0, "active_races": 0, "active_practices": 0,
            },
        )


class TestAdminAndPerformanceViews(unittest.TestCase):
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

    def test_performance_and_admin_views_refresh(self) -> None:
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())

        perf = PerformanceView(
            self.root,
            _StubPerfController(),  # type: ignore[arg-type]
            font_family="Segoe UI",
            submit=sync_submit,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
        )
        perf.refresh()
        self.assertEqual(perf.best_wpm_var.get(), "88.00")
        self.assertEqual(len(perf.table.get_children()), 1)

        admin = AdminView(
            self.root,
            _StubAdminController(),  # type: ignore[arg-type]
            display_name="Quản trị",
            font_family="Segoe UI",
            submit=sync_submit,
            on_logout=lambda: None,
            on_disconnect=lambda: None,
            on_login_screen=lambda _: None,
            on_leave=lambda _m, _f: None,
        )
        admin.refresh()
        self.assertEqual(len(admin.text_table.get_children()), 1)
        admin.load_accounts(1)
        self.assertEqual(len(admin.account_table.get_children()), 1)
        admin.load_stats()
        self.assertEqual(admin.stats_vars["total_texts"].get(), "9")
        self.assertEqual(admin.stats_vars["connected_clients"].get(), "1")


if __name__ == "__main__":
    unittest.main()
