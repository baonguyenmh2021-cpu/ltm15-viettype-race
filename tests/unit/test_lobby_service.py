"""Room list filtering and pagination."""

from dataclasses import replace
import unittest

from common.enums import Difficulty, RoomState, RoomType
from common.models import RoomMember, RoomSnapshot
from server.business.lobby.lobby_service import LobbyService
from server.business.room.room_registry import RoomRegistry


class TestLobbyService(unittest.TestCase):
    def setUp(self):
        self.rooms = RoomRegistry(assert_owner=lambda: None)
        self.lobby = LobbyService(self.rooms)

    def save_room(self, room_id, name, difficulty, *, room_type=RoomType.PUBLIC):
        room = RoomSnapshot(
            room_id=room_id,
            state=RoomState.WAITING,
            members=(RoomMember("host", "Hằng", False),),
            host_id="host",
            capacity=4,
            difficulty=difficulty,
            room_name=name,
        )
        self.rooms.save(room, room_type=room_type)
        return room

    def test_lists_latest_snapshot_of_public_and_private_rooms(self):
        self.save_room("R002", "Phòng mở", Difficulty.EASY)
        room = self.save_room("R001", "Đua cùng bạn bè", Difficulty.HARD,
                              room_type=RoomType.PRIVATE)
        self.rooms.save(
            replace(room, state=RoomState.RACING,
                    members=(*room.members, RoomMember("guest", "Huyền", True))),
            room_type=RoomType.PRIVATE,
        )
        first = self.lobby.list_rooms(page=1, page_size=1)
        self.assertEqual(first, {
            "page": 1, "page_size": 1, "total": 2,
            "rooms": [{
                "room_id": "R001", "room_name": "Đua cùng bạn bè", "room_type": "PRIVATE",
                "difficulty": "HARD", "state": "RACING", "player_count": 2, "capacity": 4,
            }],
        })
        second = self.lobby.list_rooms(page=2, page_size=1)
        self.assertEqual(second["rooms"][0]["room_id"], "R002")
        self.assertEqual(self.lobby.list_rooms(page=3, page_size=1), {
            "page": 3, "page_size": 1, "total": 2, "rooms": [],
        })

    def test_filters_before_pagination_using_normalized_vietnamese_text(self):
        self.save_room("R001", "Đua gõ một", Difficulty.HARD)
        self.save_room("R002", "Đua gõ hai", Difficulty.EASY)
        self.save_room("R003", "Chạy thử", Difficulty.EASY)
        result = self.lobby.list_rooms(
            page=1, page_size=1, search=" GO\u0303 ", difficulty=Difficulty.EASY,
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual([room["room_id"] for room in result["rooms"]], ["R002"])
