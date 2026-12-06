"""Unit tests for TextProvider and RaceEngine lifecycle."""

import unittest

from common.enums import Difficulty, ParticipantState, RaceState, RoomState, RoomType
from common.models import RoomMember, RoomSnapshot
from server.business.race.race_engine import (
    CountdownTickEffect,
    RaceCancelledEffect,
    RaceEngine,
    RaceFinishedEffect,
    RaceStartedEffect,
)
from server.business.race.text_provider import TextProvider, default_passages


def _waiting_room(members: tuple[RoomMember, ...]) -> RoomSnapshot:
    return RoomSnapshot(
        room_id="room1",
        state=RoomState.WAITING,
        members=members,
        host_id=members[0].id,
        capacity=4,
        difficulty=Difficulty.EASY,
        room_name="Phòng đua",
    )


class TestRaceEngine(unittest.TestCase):
    def test_default_passages_cover_all_difficulties(self) -> None:
        passages = default_passages()
        provider = TextProvider(passages)
        for level in Difficulty:
            picked = provider.select_random(level)
            self.assertIsNotNone(picked)
            self.assertEqual(picked.difficulty, level)
        self.assertIsNone(TextProvider(()).select_random(Difficulty.EASY))

    def test_countdown_ticks_to_go_and_ignores_stale_generation(self) -> None:
        engine = RaceEngine(countdown_seconds=3, race_timeout_seconds=180)
        room = _waiting_room((RoomMember("s1", "An", True), RoomMember("s2", "Bình", True)))
        text = TextProvider().select_random(Difficulty.EASY)

        race = engine.start_countdown(room, text)
        self.assertEqual(race.state, RaceState.COUNTDOWN)
        self.assertEqual(race.countdown_remaining, 3)

        # Stale generation does nothing.
        self.assertIsNone(engine.advance_countdown(race.race_id, race.generation + 1, now_ns=10))

        tick2 = engine.advance_countdown(race.race_id, race.generation, now_ns=1_000)
        self.assertEqual(tick2, CountdownTickEffect(race.race_id, "room1", 2, race.generation))

        tick1 = engine.advance_countdown(race.race_id, race.generation, now_ns=2_000)
        self.assertEqual(tick1, CountdownTickEffect(race.race_id, "room1", 1, race.generation))

        started = engine.advance_countdown(race.race_id, race.generation, now_ns=3_000)
        self.assertEqual(started, RaceStartedEffect(race.race_id, "room1", 180, race.generation))
        self.assertEqual(race.state, RaceState.RACING)
        self.assertEqual(race.go_at_ns, 3_000)
        self.assertTrue(all(p.state is ParticipantState.RACING for p in race.participants.values()))

    def test_leave_during_countdown_cancels_when_below_two(self) -> None:
        engine = RaceEngine(countdown_seconds=3)
        room = _waiting_room((RoomMember("s1", "An", True), RoomMember("s2", "Bình", True)))
        race = engine.start_countdown(room, TextProvider().select_random(Difficulty.EASY))
        old_gen = race.generation

        effect = engine.handle_member_removed("room1", "s2", reason="LEFT")
        self.assertEqual(
            effect,
            RaceCancelledEffect(race.race_id, "room1", "INSUFFICIENT_PLAYERS", ("s1",)),
        )
        self.assertEqual(race.state, RaceState.CANCELLED)
        self.assertIsNone(engine.advance_countdown(race.race_id, old_gen, now_ns=5_000))

    def test_leave_during_racing_marks_dnf_and_timeout_finalizes(self) -> None:
        engine = RaceEngine(countdown_seconds=1)
        room = _waiting_room((
            RoomMember("s1", "An", True),
            RoomMember("s2", "Bình", True),
            RoomMember("s3", "Chi", True),
        ))
        race = engine.start_countdown(room, TextProvider().select_random(Difficulty.EASY))
        engine.advance_countdown(race.race_id, race.generation, now_ns=1_000)

        # One player leaves: race continues for the remaining two.
        self.assertIsNone(engine.handle_member_removed("room1", "s2", reason="DISCONNECTED"))
        self.assertEqual(race.participants["s2"].state, ParticipantState.DNF)
        self.assertEqual(race.state, RaceState.RACING)
        self.assertEqual(engine.audience_ids(race.race_id), ("s1", "s3"))

        # Timeout marks remaining RACING players as DNF and finishes the race.
        finished = engine.handle_timeout(race.race_id, race.generation)
        self.assertIsInstance(finished, RaceFinishedEffect)
        self.assertEqual(race.state, RaceState.FINISHED)
        self.assertEqual(
            {item.id: item.status for item in finished.results.results},
            {
                "s1": ParticipantState.DNF,
                "s2": ParticipantState.DNF,
                "s3": ParticipantState.DNF,
            },
        )


if __name__ == "__main__":
    unittest.main()
