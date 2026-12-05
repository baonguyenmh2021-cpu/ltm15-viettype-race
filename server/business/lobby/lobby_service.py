"""Read the room directory for the VTRP room list."""

from common.enums import Difficulty
from common.validators import DEFAULT_PAGE_SIZE, canonical_name
from server.business.room.room_registry import RoomRegistry


class LobbyService:
    def __init__(self, rooms: RoomRegistry) -> None:
        self._rooms = rooms

    def list_rooms(
        self,
        *,
        page: int,
        page_size: int = DEFAULT_PAGE_SIZE,
        search: str = "",
        difficulty: Difficulty | None = None,
    ) -> dict[str, object]:
        """Build the response for a validated LIST_ROOMS request."""
        search_key = canonical_name(search)
        matching = [
            room
            for room in self._rooms.list_rooms()
            if (difficulty is None or room.snapshot.difficulty is difficulty)
            and (not search_key or search_key in canonical_name(room.snapshot.room_name))
        ]
        matching.sort(key=lambda room: room.snapshot.room_id)
        start = (page - 1) * page_size
        rooms = []
        for room in matching[start:start + page_size]:
            snapshot = room.snapshot
            rooms.append({
                "room_id": snapshot.room_id,
                "room_name": snapshot.room_name,
                "room_type": room.room_type.value,
                "difficulty": snapshot.difficulty.value,
                "state": snapshot.state.value,
                "player_count": len(snapshot.members),
                "capacity": snapshot.capacity,
            })
        return {"page": page, "page_size": page_size, "total": len(matching), "rooms": rooms}
