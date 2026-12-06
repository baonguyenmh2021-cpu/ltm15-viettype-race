"""Room membership and access rules, applied on the coordinator thread."""

from dataclasses import replace
from hmac import compare_digest, digest
from secrets import token_bytes
from uuid import uuid4

from common.enums import Difficulty, RoomState, RoomType
from common.error_codes import ErrorCode
from common.models import RoomMember, RoomSnapshot
from server.application.command_dispatcher import CommandRejected
from server.business.room.room_registry import RoomRegistry


class RoomService:
    def __init__(self, rooms: RoomRegistry) -> None:
        self._rooms = rooms
        self._membership: dict[str, str] = {}
        self._password_key = token_bytes(32)
        self._password_tags: dict[str, bytes] = {}

    def _password_tag(self, room_id: str, password: str) -> bytes:
        return digest(self._password_key, f"{room_id}\0{password}".encode("utf-8"), "sha256")

    def room_for(self, session_id: str | None) -> RoomSnapshot | None:
        room_id = self._membership.get(session_id) if session_id is not None else None
        return self._rooms.get(room_id).snapshot if room_id is not None else None

    def create(
        self, member: RoomMember, *, name: str, capacity: int, room_type: RoomType,
        difficulty: Difficulty, password: str | None,
    ) -> RoomSnapshot:
        if self.room_for(member.id) is not None:
            raise CommandRejected(ErrorCode.ALREADY_IN_ROOM)
        room_id = uuid4().hex
        snapshot = RoomSnapshot(
            room_id=room_id, state=RoomState.WAITING, members=(member,), host_id=member.id,
            capacity=capacity, difficulty=difficulty, room_name=name,
        )
        if room_type is RoomType.PRIVATE:
            if password is None:
                raise CommandRejected(ErrorCode.INVALID_ARGUMENT)
            self._password_tags[room_id] = self._password_tag(room_id, password)
        self._rooms.save(snapshot, room_type=room_type)
        self._membership[member.id] = room_id
        return snapshot

    def join(self, member: RoomMember, room_id: str, password: str | None) -> RoomSnapshot:
        if self.room_for(member.id) is not None:
            raise CommandRejected(ErrorCode.ALREADY_IN_ROOM)
        room = self._rooms.get(room_id)
        if room is None:
            raise CommandRejected(ErrorCode.ROOM_NOT_FOUND)
        snapshot = room.snapshot
        if snapshot.state is not RoomState.WAITING:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        if room.room_type is RoomType.PRIVATE:
            if password is None or not compare_digest(
                self._password_tag(room_id, password), self._password_tags[room_id],
            ):
                raise CommandRejected(ErrorCode.WRONG_ROOM_PASSWORD)
        if len(snapshot.members) >= snapshot.capacity:
            raise CommandRejected(ErrorCode.ROOM_FULL)
        snapshot = replace(snapshot, members=(*snapshot.members, member))
        self._rooms.save(snapshot, room_type=room.room_type)
        self._membership[member.id] = room_id
        return snapshot

    def leave(self, session_id: str | None) -> RoomSnapshot | None:
        snapshot = self.room_for(session_id)
        if snapshot is None:
            return None
        room_id = snapshot.room_id
        members = tuple(member for member in snapshot.members if member.id != session_id)
        del self._membership[session_id]
        if not members:
            self._rooms.remove(room_id)
            self._password_tags.pop(room_id, None)
            return None
        host = members[0].id if snapshot.host_id == session_id else snapshot.host_id
        updated = replace(snapshot, members=members, host_id=host)
        self._rooms.save(updated, room_type=self._rooms.get(room_id).room_type)
        return updated

    def set_ready(self, session_id: str | None, ready: bool) -> RoomSnapshot:
        """Set one member's READY flag. Repeating the same value is accepted (idempotent)."""
        snapshot = self.room_for(session_id)
        if snapshot is None:
            raise CommandRejected(ErrorCode.NOT_IN_ROOM)
        if snapshot.state is not RoomState.WAITING:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        members = tuple(
            replace(member, ready=ready) if member.id == session_id else member
            for member in snapshot.members
        )
        return self._save_members(snapshot, members)

    def set_difficulty(self, session_id: str | None, difficulty: Difficulty) -> RoomSnapshot:
        """Host-only. Changing the text pool invalidates every READY (DEC-41)."""
        snapshot = self.room_for(session_id)
        if snapshot is None:
            raise CommandRejected(ErrorCode.NOT_IN_ROOM)
        if snapshot.host_id != session_id:
            raise CommandRejected(ErrorCode.NOT_ROOM_HOST)
        if snapshot.state is not RoomState.WAITING:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        members = tuple(replace(member, ready=False) for member in snapshot.members)
        return self._save_members(replace(snapshot, difficulty=difficulty), members)

    def _save_members(self, snapshot: RoomSnapshot, members: tuple[RoomMember, ...]) -> RoomSnapshot:
        updated = replace(snapshot, members=members)
        self._rooms.save(updated, room_type=self._rooms.get(snapshot.room_id).room_type)
        return updated
