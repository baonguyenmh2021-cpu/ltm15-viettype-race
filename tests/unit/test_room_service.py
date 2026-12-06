"""Room membership rules: READY, UNREADY and SET_DIFFICULTY."""

import unittest

from common.enums import Difficulty, RoomState, RoomType
from common.error_codes import ErrorCode
from common.models import RoomMember
from server.application.command_dispatcher import CommandRejected
from server.business.room.room_registry import RoomRegistry
from server.business.room.room_service import RoomService


class TestRoomReadyAndDifficulty(unittest.TestCase):
    def setUp(self):
        self.rooms = RoomRegistry(assert_owner=lambda: None)
        self.service = RoomService(self.rooms)
        self.host = RoomMember("host", "Hằng", False)
        self.guest = RoomMember("guest", "Huyền", False)
        self.room = self.service.create(
            self.host, name="Phòng thử", capacity=4, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        self.service.join(self.guest, self.room.room_id, None)

    def ready_flags(self):
        return {member.id: member.ready for member in self.service.room_for("host").members}

    def test_ready_and_unready_change_only_the_caller(self):
        self.service.set_ready("guest", True)
        self.assertEqual(self.ready_flags(), {"host": False, "guest": True})
        self.service.set_ready("guest", False)
        self.assertEqual(self.ready_flags(), {"host": False, "guest": False})

    def test_repeating_the_same_ready_value_is_accepted(self):
        self.service.set_ready("host", True)
        again = self.service.set_ready("host", True)
        self.assertTrue(again.members[0].ready)

    def test_ready_is_saved_in_the_registry_snapshot(self):
        self.service.set_ready("host", True)
        self.assertTrue(self.rooms.get(self.room.room_id).snapshot.members[0].ready)

    def test_set_difficulty_changes_room_and_resets_every_ready(self):
        self.service.set_ready("host", True)
        self.service.set_ready("guest", True)
        updated = self.service.set_difficulty("host", Difficulty.HARD)
        self.assertEqual(updated.difficulty, Difficulty.HARD)
        self.assertEqual(self.ready_flags(), {"host": False, "guest": False})
        self.assertEqual(self.rooms.get(self.room.room_id).snapshot.difficulty, Difficulty.HARD)

    def test_only_host_may_change_difficulty(self):
        with self.assertRaises(CommandRejected) as caught:
            self.service.set_difficulty("guest", Difficulty.HARD)
        self.assertEqual(caught.exception.code, ErrorCode.NOT_ROOM_HOST)
        self.assertEqual(self.service.room_for("host").difficulty, Difficulty.EASY)

    def test_commands_need_a_room(self):
        for call in (lambda: self.service.set_ready("stranger", True),
                     lambda: self.service.set_difficulty("stranger", Difficulty.HARD)):
            with self.assertRaises(CommandRejected) as caught:
                call()
            self.assertEqual(caught.exception.code, ErrorCode.NOT_IN_ROOM)

    def test_commands_are_rejected_after_waiting_ends(self):
        from dataclasses import replace
        racing = replace(self.service.room_for("host"), state=RoomState.COUNTDOWN)
        self.rooms.save(racing, room_type=RoomType.PUBLIC)
        for call in (lambda: self.service.set_ready("host", True),
                     lambda: self.service.set_difficulty("host", Difficulty.HARD)):
            with self.assertRaises(CommandRejected) as caught:
                call()
            self.assertEqual(caught.exception.code, ErrorCode.INVALID_STATE)


if __name__ == "__main__":
    unittest.main()
