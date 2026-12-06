"""Unit tests for RankingController, SidebarNav, and ranking/profile Tkinter views."""

from datetime import datetime, timedelta, timezone
import gc
from types import SimpleNamespace
import tkinter as tk
import unittest

from client.features.profile.view import ProfileView
from client.features.ranking.controller import (
    HistoryEntry,
    HistoryPage,
    LeaderboardEntry,
    LeaderboardPage,
    PersonalRecordItem,
    PersonalRecordsSummary,
    PlayerProfile,
    RaceDetail,
    RankingController,
    RankingError,
    recent_vietnam_weeks,
)
from client.features.ranking.history_view import HistoryView
from client.features.ranking.leaderboard_view import LeaderboardView
from client.features.ranking.records_view import RecordsView
from client.network.request_tracker import PendingRequest, RequestResult, RequestStatus
from client.ui.sidebar import SidebarNav
from common.commands import ClientCommand
from common.enums import Difficulty, ParticipantState, Role
from common.error_codes import ErrorCode


class _FakeSession:
    def __init__(
        self,
        status: RequestStatus,
        *,
        data: dict[str, object] | None = None,
        code: ErrorCode | None = None,
    ) -> None:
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
        item = RequestResult(
            request=self._last_request,
            status=self._status,
            completed_at=0.1,
            response=response,  # type: ignore[arg-type]
        )
        return SimpleNamespace(disconnected=False, items=(item,))


def _ok_session(data: dict[str, object]) -> _FakeSession:
    return _FakeSession(RequestStatus.OK, data=data)


def _err_session(code: ErrorCode) -> _FakeSession:
    return _FakeSession(RequestStatus.ERR, code=code)


class TestRecentVietnamWeeks(unittest.TestCase):
    def test_monday_to_sunday_bounds_in_utc_plus_7(self) -> None:
        # Sunday 2026-12-06 20:00 UTC is already Monday 2026-12-07 03:00 UTC+7.
        utc_dt = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)
        weeks = recent_vietnam_weeks(count=2, now=utc_dt)
        self.assertEqual(weeks[0][0], "2026-12-07")
        self.assertIn("(Tuần này)", weeks[0][1])
        self.assertEqual(weeks[1][0], "2026-11-30")
        self.assertNotIn("(Tuần này)", weeks[1][1])


class TestRankingController(unittest.TestCase):
    def test_get_leaderboard_parses_page_and_entries(self) -> None:
        session = _ok_session({
            "week_start": "2026-12-07",
            "week_end_exclusive": "2026-12-14",
            "page": 1,
            "page_size": 20,
            "total": 1,
            "entries": [{
                "rank": 1,
                "player_id": 7,
                "display_name": "An",
                "race_id": "race-1",
                "wpm": 88.5,
                "accuracy": 97.25,
            }],
        })
        controller = RankingController(session)  # type: ignore[arg-type]
        page = controller.get_leaderboard(week_start="2026-12-07", page=1, page_size=20)
        self.assertEqual(session.sent[0][0], ClientCommand.GET_LEADERBOARD)
        self.assertEqual(page.total, 1)
        self.assertEqual(page.entries[0].display_name, "An")
        self.assertAlmostEqual(page.entries[0].wpm, 88.5)

    def test_get_records_parses_best_and_per_difficulty(self) -> None:
        sample = {
            "race_id": "race-9",
            "difficulty": "HARD",
            "title": "Bài thi khó",
            "wpm": 92.4,
            "accuracy": 98.0,
            "duration_ms": 31000,
            "finished_at": "2026-12-06T12:00:00Z",
        }
        session = _ok_session({
            "best_wpm": sample,
            "records_by_difficulty": {"EASY": None, "MEDIUM": None, "HARD": sample},
        })
        controller = RankingController(session)  # type: ignore[arg-type]
        summary = controller.get_records(difficulty=Difficulty.HARD)
        self.assertEqual(session.sent[0][1], {"difficulty": "HARD"})
        assert summary.best_wpm is not None
        self.assertEqual(summary.best_wpm.difficulty, Difficulty.HARD)
        self.assertIsNone(summary.records_by_difficulty[Difficulty.EASY])
        assert summary.records_by_difficulty[Difficulty.HARD] is not None
        self.assertEqual(summary.records_by_difficulty[Difficulty.HARD].title, "Bài thi khó")

    def test_get_history_and_race_detail_and_profile(self) -> None:
        history_session = _ok_session({
            "page": 1,
            "page_size": 20,
            "total": 2,
            "entries": [
                {
                    "race_id": "r1",
                    "title": "Đoạn 1",
                    "difficulty": "EASY",
                    "status": "COMPLETED",
                    "rank": 1,
                    "wpm": 75.0,
                    "accuracy": 95.0,
                    "duration_ms": 24000,
                    "ended_at": "2026-12-06T10:00:00Z",
                    "dnf_reason": None,
                },
                {
                    "race_id": "r2",
                    "title": "Đoạn 2",
                    "difficulty": "MEDIUM",
                    "status": "DNF",
                    "rank": None,
                    "wpm": None,
                    "accuracy": None,
                    "duration_ms": None,
                    "ended_at": "2026-12-06T09:00:00Z",
                    "dnf_reason": "TIMEOUT",
                },
            ],
        })
        history = RankingController(history_session).get_history()  # type: ignore[arg-type]
        self.assertEqual(len(history.entries), 2)
        self.assertEqual(history.entries[0].status, ParticipantState.COMPLETED)
        self.assertIsNone(history.entries[1].wpm)

        detail_session = _ok_session({
            "race_id": "r1",
            "text_version_id": "tv-1",
            "title": "Đoạn 1",
            "difficulty": "EASY",
            "total_chars": 150,
            "participant_count": 2,
            "started_at": "2026-12-06T09:59:00Z",
            "ended_at": "2026-12-06T10:00:00Z",
            "end_reason": "ALL_FINISHED",
            "status": "COMPLETED",
            "rank": 1,
            "correct_chars": 150,
            "wpm": 75.0,
            "accuracy": 95.0,
            "duration_ms": 24000,
            "finished_at": "2026-12-06T09:59:24Z",
            "dnf_reason": None,
        })
        detail = RankingController(detail_session).get_race_detail("r1")  # type: ignore[arg-type]
        self.assertEqual(detail.total_chars, 150)
        self.assertEqual(detail.end_reason, "ALL_FINISHED")

        profile_session = _ok_session({
            "player_id": 5,
            "username": "quyen",
            "display_name": "Quyen",
            "role": "PLAYER",
        })
        profile = RankingController(profile_session).get_profile()  # type: ignore[arg-type]
        self.assertEqual(profile.role, Role.PLAYER)
        self.assertEqual(profile.username, "quyen")

        update_session = _ok_session({
            "player_id": 5,
            "username": "quyen",
            "display_name": "Quyên Mới",
            "role": "PLAYER",
        })
        updated = RankingController(update_session).update_profile("  Quyên Mới  ")  # type: ignore[arg-type]
        self.assertEqual(update_session.sent[0], (ClientCommand.UPDATE_PROFILE, {"display_name": "Quyên Mới"}))
        self.assertEqual(updated.display_name, "Quyên Mới")

        pw_session = _ok_session({})
        RankingController(pw_session).change_password("OldPass1!", "NewPass2@")  # type: ignore[arg-type]
        self.assertEqual(
            pw_session.sent[0],
            (ClientCommand.CHANGE_PASSWORD, {"current_password": "OldPass1!", "new_password": "NewPass2@"}),
        )
        with self.assertRaises(RankingError):
            RankingController(pw_session).change_password("Same123!", "Same123!")  # type: ignore[arg-type]

    def test_error_status_raises_ranking_error(self) -> None:
        session = _err_session(ErrorCode.FORBIDDEN)
        controller = RankingController(session)  # type: ignore[arg-type]
        with self.assertRaises(RankingError) as ctx:
            controller.get_profile()
        self.assertEqual(ctx.exception.code, ErrorCode.FORBIDDEN)


class _StubRankingController:
    def get_leaderboard(self, *, week_start: str, page: int = 1, page_size: int = 20) -> LeaderboardPage:
        return LeaderboardPage(
            week_start=week_start,
            week_end_exclusive="2026-12-14",
            page=page,
            page_size=page_size,
            total=1,
            entries=(LeaderboardEntry(1, 7, "An", "r1", 90.0, 98.5),),
        )

    def get_records(self) -> PersonalRecordsSummary:
        rec = PersonalRecordItem("r1", Difficulty.MEDIUM, "Văn bản mẫu", 85.0, 96.0, 28000, "2026-12-06T12:00:00Z")
        return PersonalRecordsSummary(
            best_wpm=rec,
            records_by_difficulty={Difficulty.EASY: None, Difficulty.MEDIUM: rec, Difficulty.HARD: None},
        )

    def get_history(self, *, page: int = 1, page_size: int = 20, status=None) -> HistoryPage:
        return HistoryPage(
            page=page,
            page_size=page_size,
            total=1,
            entries=(
                HistoryEntry(
                    "r1", "Văn bản mẫu", Difficulty.EASY, ParticipantState.COMPLETED,
                    1, 70.0, 95.0, 25000, "2026-12-06T12:00:00Z", None,
                ),
            ),
        )

    def get_race_detail(self, race_id: str) -> RaceDetail:
        return RaceDetail(
            race_id, "tv-1", "Văn bản mẫu", Difficulty.EASY, 120, 2,
            "2026-12-06T11:59:00Z", "2026-12-06T12:00:00Z", "ALL_FINISHED",
            ParticipantState.COMPLETED, 1, 120, 70.0, 95.0, 25000, "2026-12-06T11:59:25Z", None,
        )

    def get_profile(self) -> PlayerProfile:
        return PlayerProfile(player_id=7, username="an", display_name="An", role=Role.PLAYER)

    def update_profile(self, display_name: str) -> PlayerProfile:
        return PlayerProfile(player_id=7, username="an", display_name=display_name, role=Role.PLAYER)

    def change_password(self, current_password: str, new_password: str) -> None:
        return None


class TestSidebarAndViews(unittest.TestCase):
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

    def test_sidebar_nav_visibility_for_player_vs_guest(self) -> None:
        nav_clicks: list[str] = []
        player_nav = SidebarNav(
            self.root,
            display_name="An",
            role=Role.PLAYER,
            font_family="Segoe UI",
            on_navigate=nav_clicks.append,
            on_logout=lambda: None,
            on_disconnect=lambda: None,
        )
        self.assertEqual(
            set(player_nav._nav_buttons),
            {"lobby", "practice", "online", "leaderboard", "profile", "history", "records", "performance"},
        )
        player_nav._nav_buttons["records"].invoke()
        self.assertEqual(nav_clicks, ["records"])
        player_nav.set_active("records")
        self.assertEqual(player_nav._active, "records")
        player_nav.set_display_name("An Mới")
        self.assertEqual(player_nav._user_var.get(), "An Mới · Tài khoản")
        player_nav.set_navigation_locked(True)
        self.assertEqual(str(player_nav._nav_buttons["lobby"].cget("state")), "disabled")
        player_nav.set_navigation_locked(False)
        self.assertEqual(str(player_nav._nav_buttons["lobby"].cget("state")), "normal")

        guest_nav = SidebarNav(
            self.root,
            display_name="Khách 1",
            role=Role.GUEST,
            font_family="Segoe UI",
            on_navigate=lambda _: None,
            on_logout=lambda: None,
            on_disconnect=lambda: None,
        )
        self.assertEqual(set(guest_nav._nav_buttons), {"lobby", "practice", "online", "leaderboard"})

    def test_ranking_and_profile_views_refresh(self) -> None:
        stub = _StubRankingController()
        sync_submit = lambda fn, on_ok, on_error=None: on_ok(fn())

        lb = LeaderboardView(
            self.root, stub, player_id=7, font_family="Segoe UI", submit=sync_submit,  # type: ignore[arg-type]
            on_login_screen=lambda _: None, on_leave=lambda _m, _f: None,
        )
        lb.refresh()
        self.assertEqual(lb._podium_vars[1][0].get(), "An")
        self.assertEqual(lb._podium_vars[0][0].get(), "—")
        rows = lb.table.get_children()
        self.assertEqual(len(rows), 1)
        self.assertEqual(lb.table.item(rows[0], "values")[1], "An (Bạn)")

        rec = RecordsView(
            self.root, stub, font_family="Segoe UI", submit=sync_submit,  # type: ignore[arg-type]
            on_login_screen=lambda _: None, on_leave=lambda _m, _f: None,
        )
        rec.refresh()
        self.assertEqual(rec.overall_wpm.get(), "85.00 WPM")

        hist = HistoryView(
            self.root, stub, font_family="Segoe UI", submit=sync_submit,  # type: ignore[arg-type]
            on_login_screen=lambda _: None, on_leave=lambda _m, _f: None,
        )
        hist.refresh()
        self.assertEqual(len(hist.table.get_children()), 1)

        updated_profiles: list[PlayerProfile] = []
        prof = ProfileView(
            self.root, stub, font_family="Segoe UI", submit=sync_submit,  # type: ignore[arg-type]
            on_login_screen=lambda _: None, on_leave=lambda _m, _f: None,
            on_profile_updated=updated_profiles.append,
        )
        prof.refresh()
        self.assertEqual(prof.username_var.get(), "an")
        self.assertEqual(prof.player_id_var.get(), "#7")
        self.assertEqual(prof.edit_display_name_var.get(), "An")

        prof.edit_display_name_var.set("An Mới")
        prof._save_profile()
        self.assertEqual(prof.display_name_var.get(), "An Mới")
        self.assertEqual(len(updated_profiles), 1)
        self.assertEqual(updated_profiles[0].display_name, "An Mới")

        prof.current_password_var.set("OldPass123!")
        prof.new_password_var.set("NewPass456!")
        prof.confirm_password_var.set("Mismatch!")
        prof._change_password()
        self.assertIn("chưa khớp", prof.message.get())

        prof.confirm_password_var.set("NewPass456!")
        prof._change_password()
        self.assertEqual(prof.current_password_var.get(), "")
        self.assertEqual(prof.new_password_var.get(), "")
        self.assertEqual(prof.confirm_password_var.get(), "")
        self.assertIn("thành công", prof.message.get())


if __name__ == "__main__":
    unittest.main()
