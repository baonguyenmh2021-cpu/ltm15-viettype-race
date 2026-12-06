"""Unit tests for the multi-theme UI engine, persistence, and live switching."""

import gc
import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from client.features.admin.view import AdminView
from client.features.connection.view import ConnectionView
from client.features.race.race_canvas import RaceCanvas
from client.features.race.result_view import ResultView
from client.features.ranking.performance_view import PerformanceView
from client.ui.sidebar import SidebarNav
from client.ui.theme import (
    THEME_CHOICES, THEMES, apply_theme, get_active_theme_key, get_palette,
    load_theme_preference, save_theme_preference, set_active_theme,
)
from common.enums import ParticipantState, RaceState, Role
from common.models import RaceResultItem, RaceResultSnapshot, RoomMember


class _FakeDiscovery:
    udp_port = 5051

    def discover(self):
        return ()


class _FakeConnectionController:
    def __init__(self) -> None:
        self._discovery = _FakeDiscovery()
        self.session = None

    @property
    def udp_port(self) -> int:
        return self._discovery.udp_port

    def disconnect(self) -> None:
        return None


class TestThemePalettesAndPersistence(unittest.TestCase):
    def tearDown(self) -> None:
        set_active_theme("light")

    def test_all_four_themes_registered_with_valid_hex_colors(self) -> None:
        self.assertEqual(
            [key for key, _ in THEME_CHOICES],
            ["light", "dark", "ocean", "sunset"],
        )
        backgrounds = set()
        for key, _label in THEME_CHOICES:
            palette = THEMES[key]
            backgrounds.add(palette.BACKGROUND)
            for field_name in (
                "BACKGROUND", "SURFACE", "SURFACE_ALT", "TEXT", "MUTED",
                "BORDER", "BLUE", "SUCCESS", "ERROR", "HERO",
            ):
                value = getattr(palette, field_name)
                self.assertRegex(value, r"^#[0-9A-Fa-f]{6}$", f"{key}.{field_name}")
        self.assertEqual(len(backgrounds), 4)

    def test_preference_roundtrip_and_invalid_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pref_path = Path(tmp) / "ui_theme.json"
            self.assertEqual(load_theme_preference(pref_path), "light")

            save_theme_preference("ocean", pref_path)
            self.assertEqual(load_theme_preference(pref_path), "ocean")
            payload = json.loads(pref_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["theme"], "ocean")

            pref_path.write_text("{invalid-json", encoding="utf-8")
            self.assertEqual(load_theme_preference(pref_path), "light")

            pref_path.write_text(json.dumps({"theme": "unknown_key"}), encoding="utf-8")
            self.assertEqual(load_theme_preference(pref_path), "light")


class TestLiveThemeSwitching(unittest.TestCase):
    def setUp(self) -> None:
        set_active_theme("light")
        self.root = tk.Tk()
        self.root.withdraw()
        self._views: list[ConnectionView] = []

    def tearDown(self) -> None:
        for view in self._views:
            view._executor.shutdown(wait=False)
        set_active_theme("light")
        self.root.destroy()
        del self.root
        gc.collect()

    def test_apply_theme_updates_multiple_views_live(self) -> None:
        sidebar = SidebarNav(
            self.root,
            display_name="tester",
            role=Role.PLAYER,
            font_family="Segoe UI",
            on_navigate=lambda _tab: None,
            on_logout=lambda: None,
            on_disconnect=lambda: None,
        )
        admin = AdminView(
            self.root,
            SimpleNamespace(),
            display_name="admin",
            font_family="Segoe UI",
            submit=lambda fn, ok, on_error=None: None,
            on_logout=lambda: None,
            on_disconnect=lambda: None,
            on_login_screen=lambda _msg: None,
            on_leave=lambda _msg, _err: None,
        )
        admin._set_message("Lưu thành công", "SUCCESS")

        perf = PerformanceView(
            self.root,
            SimpleNamespace(),
            font_family="Segoe UI",
            submit=lambda fn, ok, on_error=None: None,
            on_login_screen=lambda _msg: None,
            on_leave=lambda _msg, _err: None,
        )

        members = (
            RoomMember("s1", "Alice", True),
            RoomMember("s2", "Bob", True),
        )
        canvas = RaceCanvas(self.root, members=members, identity_id="s1", font_family="Segoe UI")

        snapshot = RaceResultSnapshot(
            race_id="r1",
            state=RaceState.FINISHED,
            results=(
                RaceResultItem("s1", "Alice", 1, 90.0, 99.0, 12000, ParticipantState.COMPLETED),
                RaceResultItem("s2", "Bob", None, 45.0, 88.0, 8000, ParticipantState.DNF),
            ),
        )
        result_view = ResultView(
            self.root,
            room_id="room1",
            room_name="Phòng thử",
            result=snapshot,
            identity_id="s1",
            role=Role.PLAYER,
            is_host=True,
            font_family="Segoe UI",
            on_replay=lambda: None,
            on_leave=lambda: None,
        )
        self.root.update_idletasks()

        for key in ("dark", "ocean", "sunset", "light"):
            palette = apply_theme(self.root, key, "Segoe UI")
            self.root.update_idletasks()
            self.assertEqual(get_active_theme_key(), key)
            self.assertEqual(self.root.cget("bg"), palette.BACKGROUND)
            self.assertEqual(sidebar.cget("bg"), palette.SURFACE)
            self.assertEqual(admin.cget("bg"), palette.BACKGROUND)
            self.assertEqual(admin._feedback.cget("fg"), palette.SUCCESS)
            self.assertEqual(perf.cget("bg"), palette.BACKGROUND)
            self.assertEqual(canvas.cget("bg"), palette.SURFACE)
            self.assertEqual(result_view.cget("bg"), palette.BACKGROUND)
            self.assertEqual(str(result_view.table.tag_configure("dnf", "foreground")), palette.ERROR)

        admin.destroy()
        result_view.destroy()
        apply_theme(self.root, "ocean", "Segoe UI")
        self.root.update_idletasks()

    def test_connection_theme_picker_switches_and_persists(self) -> None:
        saved: list[str] = []
        with (
            patch("client.features.connection.view.load_theme_preference", return_value="light"),
            patch("client.features.connection.view.save_theme_preference", side_effect=saved.append),
        ):
            view = ConnectionView(self.root, _FakeConnectionController(), default_port=5050)
            self._views.append(view)
            self.root.update_idletasks()

            view.theme_var.set(get_palette("dark").label)
            view._on_theme_selected()
            self.root.update_idletasks()

            self.assertEqual(saved, ["dark"])
            self.assertEqual(get_active_theme_key(), "dark")
            self.assertEqual(self.root.cget("bg"), get_palette("dark").BACKGROUND)
            self.assertEqual(view._panel.cget("bg"), get_palette("dark").SURFACE)


if __name__ == "__main__":
    unittest.main()
