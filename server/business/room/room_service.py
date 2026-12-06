"""Room membership and access rules, applied on the coordinator thread."""

import math
from dataclasses import replace
from hmac import compare_digest, digest
from secrets import token_bytes
from uuid import uuid4

from common.constants import MIN_ROOM_PLAYERS, READY_TIMEOUT_SECONDS
from common.enums import Difficulty, RoomState, RoomType
from common.error_codes import ErrorCode
from common.models import RoomMember, RoomSnapshot
from server.application.command_dispatcher import CommandRejected
from server.business.room.room_registry import RoomRegistry


NANOSECONDS_PER_SECOND = 1_000_000_000
NANOSECONDS_PER_MILLISECOND = 1_000_000


class RoomService:
    def __init__(
        self,
        rooms: RoomRegistry,
        *,
        wait_timeout_seconds: float = READY_TIMEOUT_SECONDS,
    ) -> None:
        if type(wait_timeout_seconds) not in (int, float) or wait_timeout_seconds <= 0:
            raise ValueError("wait_timeout_seconds must be positive.")
        self._rooms = rooms
        self._wait_timeout_ns = int(wait_timeout_seconds * NANOSECONDS_PER_SECOND)
        self._membership: dict[str, str] = {}
        self._password_key = token_bytes(32)
        self._password_tags: dict[str, bytes] = {}
        self._wait_deadlines_ns: dict[str, int] = {}
        self._wait_generations: dict[str, int] = {}

    @property
    def wait_timeout_ns(self) -> int:
        return self._wait_timeout_ns

    def _password_tag(self, room_id: str, password: str) -> bytes:
        return digest(self._password_key, f"{room_id}\0{password}".encode("utf-8"), "sha256")

    def room_for(self, session_id: str | None) -> RoomSnapshot | None:
        room_id = self._membership.get(session_id) if session_id is not None else None
        return self._rooms.get(room_id).snapshot if room_id is not None else None

    def wait_generation(self, room_id: str) -> int:
        return self._wait_generations.get(room_id, 0)

    def wait_deadline_ns(self, room_id: str) -> int | None:
        return self._wait_deadlines_ns.get(room_id)

    def snapshot_at(self, room_id: str, now_ns: int | None = None) -> RoomSnapshot | None:
        room = self._rooms.get(room_id)
        if room is None:
            return None
        snapshot = room.snapshot
        deadline_ns = self._wait_deadlines_ns.get(room_id)
        if snapshot.state is not RoomState.WAITING or deadline_ns is None or now_ns is None:
            return replace(snapshot, wait_remaining_ms=None)
        remaining_ms = max(0, math.ceil((deadline_ns - now_ns) / NANOSECONDS_PER_MILLISECOND))
        return replace(snapshot, wait_remaining_ms=remaining_ms)

    def _start_wait_timer(self, room_id: str, now_ns: int | None) -> int:
        generation = self._wait_generations.get(room_id, 0) + 1
        self._wait_generations[room_id] = generation
        if now_ns is not None:
            self._wait_deadlines_ns[room_id] = now_ns + self._wait_timeout_ns
        return generation

    def _clear_wait_timer(self, room_id: str) -> None:
        if room_id in self._wait_deadlines_ns or room_id in self._wait_generations:
            self._wait_deadlines_ns.pop(room_id, None)
            self._wait_generations[room_id] = self._wait_generations.get(room_id, 0) + 1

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
        self._wait_generations[room_id] = 0
        return snapshot

    def join(
        self, member: RoomMember, room_id: str, password: str | None, *, now_ns: int | None = None,
    ) -> RoomSnapshot:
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
        if len(snapshot.members) >= MIN_ROOM_PLAYERS and room_id not in self._wait_deadlines_ns:
            self._start_wait_timer(room_id, now_ns)
        return self.snapshot_at(room_id, now_ns) or snapshot

    def leave(self, session_id: str | None, *, now_ns: int | None = None) -> RoomSnapshot | None:
        snapshot = self.room_for(session_id)
        if snapshot is None:
            return None
        room_id = snapshot.room_id
        members = tuple(member for member in snapshot.members if member.id != session_id)
        del self._membership[session_id]
        if not members:
            self._rooms.remove(room_id)
            self._password_tags.pop(room_id, None)
            self._wait_deadlines_ns.pop(room_id, None)
            self._wait_generations.pop(room_id, None)
            return None
        host = members[0].id if snapshot.host_id == session_id else snapshot.host_id
        updated = replace(snapshot, members=members, host_id=host)
        self._rooms.save(updated, room_type=self._rooms.get(room_id).room_type)
        if updated.state is RoomState.WAITING and len(members) < MIN_ROOM_PLAYERS:
            self._clear_wait_timer(room_id)
        return self.snapshot_at(room_id, now_ns) or updated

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

    def should_auto_start(self, room_id: str) -> bool:
        room = self._rooms.get(room_id)
        if room is None:
            return False
        snapshot = room.snapshot
        return (
            snapshot.state is RoomState.WAITING
            and len(snapshot.members) >= MIN_ROOM_PLAYERS
            and all(member.ready for member in snapshot.members)
        )

    def clear_wait_timer(self, room_id: str) -> None:
        self._clear_wait_timer(room_id)

    def begin_countdown(self, room_id: str) -> RoomSnapshot:
        room = self._rooms.get(room_id)
        if room is None:
            raise CommandRejected(ErrorCode.ROOM_NOT_FOUND)
        if room.snapshot.state is not RoomState.WAITING:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        self._clear_wait_timer(room_id)
        updated = replace(room.snapshot, state=RoomState.COUNTDOWN, wait_remaining_ms=None)
        self._rooms.save(updated, room_type=room.room_type)
        return updated

    def begin_racing(self, room_id: str) -> RoomSnapshot | None:
        room = self._rooms.get(room_id)
        if room is None:
            return None
        updated = replace(room.snapshot, state=RoomState.RACING, wait_remaining_ms=None)
        self._rooms.save(updated, room_type=room.room_type)
        return updated

    def finish_race(self, room_id: str) -> RoomSnapshot | None:
        room = self._rooms.get(room_id)
        if room is None:
            return None
        updated = replace(room.snapshot, state=RoomState.FINISHED, wait_remaining_ms=None)
        self._rooms.save(updated, room_type=room.room_type)
        return updated

    def cancel_countdown(self, room_id: str) -> RoomSnapshot | None:
        room = self._rooms.get(room_id)
        if room is None:
            return None
        self._clear_wait_timer(room_id)
        members = tuple(replace(member, ready=False) for member in room.snapshot.members)
        updated = replace(
            room.snapshot, state=RoomState.WAITING, members=members, wait_remaining_ms=None,
        )
        self._rooms.save(updated, room_type=room.room_type)
        return updated

    def replay(self, session_id: str | None, *, now_ns: int | None = None) -> RoomSnapshot:
        snapshot = self.room_for(session_id)
        if snapshot is None:
            raise CommandRejected(ErrorCode.NOT_IN_ROOM)
        if snapshot.host_id != session_id:
            raise CommandRejected(ErrorCode.NOT_ROOM_HOST)
        if snapshot.state is not RoomState.FINISHED:
            raise CommandRejected(ErrorCode.INVALID_STATE)
        room_id = snapshot.room_id
        members = tuple(replace(member, ready=False) for member in snapshot.members)
        updated = replace(snapshot, state=RoomState.WAITING, members=members, wait_remaining_ms=None)
        self._rooms.save(updated, room_type=self._rooms.get(room_id).room_type)
        if len(members) >= MIN_ROOM_PLAYERS:
            self._start_wait_timer(room_id, now_ns)
        return self.snapshot_at(room_id, now_ns) or updated

    def _save_members(self, snapshot: RoomSnapshot, members: tuple[RoomMember, ...]) -> RoomSnapshot:
        updated = replace(snapshot, members=members)
        self._rooms.save(updated, room_type=self._rooms.get(snapshot.room_id).room_type)
        return updated
