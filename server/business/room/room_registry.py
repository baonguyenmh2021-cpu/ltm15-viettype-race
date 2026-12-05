"""Current room snapshots owned by the application coordinator."""

from collections.abc import Callable
from dataclasses import dataclass

from common.enums import RoomType
from common.models import RoomSnapshot


@dataclass(frozen=True, slots=True)
class RegisteredRoom:
    snapshot: RoomSnapshot
    room_type: RoomType


class RoomRegistry:
    def __init__(self, *, assert_owner: Callable[[], None]) -> None:
        self._assert_owner = assert_owner
        self._rooms: dict[str, RegisteredRoom] = {}

    def save(self, snapshot: RoomSnapshot, *, room_type: RoomType) -> None:
        """Store the latest snapshot under its server-issued room ID."""
        self._assert_owner()
        self._rooms[snapshot.room_id] = RegisteredRoom(snapshot, room_type)

    def list_rooms(self) -> tuple[RegisteredRoom, ...]:
        self._assert_owner()
        return tuple(self._rooms.values())
