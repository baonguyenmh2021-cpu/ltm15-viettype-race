"""Race lifecycle state machine: COUNTDOWN -> GO -> RACING -> FINISHED / CANCELLED."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from common.constants import COUNTDOWN_SECONDS, MIN_ROOM_PLAYERS, RACE_TIMEOUT_SECONDS
from common.enums import ParticipantState, RaceState, Role, RoomState, TERMINAL_PARTICIPANT_STATES, TERMINAL_RACE_STATES
from common.error_codes import ErrorCode
from common.models import RaceResultItem, RaceResultSnapshot, RoomSnapshot
from server.application.command_dispatcher import CommandRejected
from server.business.race.models import RaceParticipant, RaceSession, TextPassage
from server.business.race.scoring_engine import NANOSECONDS_PER_SECOND, ScoringEngine


@dataclass(frozen=True, slots=True)
class CountdownTickEffect:
    race_id: str
    room_id: str
    seconds: int
    generation: int


@dataclass(frozen=True, slots=True)
class RaceStartedEffect:
    race_id: str
    room_id: str
    time_limit: int
    generation: int


@dataclass(frozen=True, slots=True)
class RaceCancelledEffect:
    race_id: str
    room_id: str
    reason: str
    recipient_session_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RaceFinishedEffect:
    race_id: str
    room_id: str
    results: RaceResultSnapshot


@dataclass(frozen=True, slots=True)
class FinishEffect:
    race_id: str
    room_id: str
    result_item: RaceResultItem
    race_finished: RaceFinishedEffect | None = None
    mistakes: tuple[tuple[str, int], ...] = ()


type CountdownStepEffect = CountdownTickEffect | RaceStartedEffect
type MemberLeaveEffect = RaceCancelledEffect | RaceFinishedEffect


class RaceEngine:
    """Coordinator-owned race lifecycle engine.

    Handles COUNTDOWN (3-2-1), GO monotonic timestamping, FINISH validation and
    scoring/ranking, pre-GO cancellation, RACING DNF transitions, and 180s timeout.
    """

    def __init__(
        self,
        *,
        countdown_seconds: int = COUNTDOWN_SECONDS,
        race_timeout_seconds: float = RACE_TIMEOUT_SECONDS,
        assert_owner: Callable[[], None] = lambda: None,
    ) -> None:
        if type(countdown_seconds) is not int or countdown_seconds < 1:
            raise ValueError("countdown_seconds must be a positive integer.")
        if type(race_timeout_seconds) not in (int, float) or race_timeout_seconds <= 0:
            raise ValueError("race_timeout_seconds must be positive.")
        self._countdown_seconds = countdown_seconds
        self._race_timeout_seconds = race_timeout_seconds
        self._race_timeout_ns = int(race_timeout_seconds * NANOSECONDS_PER_SECOND)
        self._assert_owner = assert_owner
        self._races: dict[str, RaceSession] = {}
        self._room_races: dict[str, str] = {}
        self._generation = 0

    @property
    def race_timeout_seconds(self) -> float:
        return self._race_timeout_seconds

    def active_count(self) -> int:
        self._assert_owner()
        return sum(1 for race in self._races.values() if race.state not in TERMINAL_RACE_STATES)

    def race_for_room(self, room_id: str) -> RaceSession | None:
        self._assert_owner()
        race_id = self._room_races.get(room_id)
        return self._races.get(race_id) if race_id is not None else None

    def race_by_id(self, race_id: str) -> RaceSession | None:
        self._assert_owner()
        return self._races.get(race_id)

    def participant_for(self, room_id: str, session_id: str | None) -> RaceParticipant | None:
        self._assert_owner()
        if session_id is None:
            return None
        race = self.race_for_room(room_id)
        if race is None:
            return None
        return race.participants.get(session_id)

    def audience_ids(self, race_id: str) -> tuple[str, ...]:
        self._assert_owner()
        race = self._races.get(race_id)
        if race is None:
            return ()
        return tuple(
            participant.session_id
            for participant in race.participants.values()
            if participant.entitled
        )

    def start_countdown(
        self,
        room: RoomSnapshot,
        text: TextPassage,
        *,
        identities: Mapping[str, tuple[Role, int | None]] | None = None,
    ) -> RaceSession:
        """Create a new race in COUNTDOWN from a WAITING room with >= 2 members."""
        self._assert_owner()
        if room.state is not RoomState.WAITING:
            raise ValueError("Race countdown requires a WAITING room.")
        if len(room.members) < MIN_ROOM_PLAYERS:
            raise ValueError("Race countdown requires at least 2 members.")
        existing = self.race_for_room(room.room_id)
        if existing is not None and existing.state in (RaceState.COUNTDOWN, RaceState.RACING):
            raise ValueError("Room already has an active race.")

        self._generation += 1
        race_id = str(uuid4())
        participants = {}
        for member in room.members:
            role, account_id = (
                identities.get(member.id, (Role.GUEST, None))
                if identities is not None else (Role.GUEST, None)
            )
            participants[member.id] = RaceParticipant(
                session_id=member.id,
                name=member.name,
                role=role,
                account_id=account_id,
            )
        race = RaceSession(
            race_id=race_id,
            room_id=room.room_id,
            state=RaceState.COUNTDOWN,
            generation=self._generation,
            text=text,
            countdown_remaining=self._countdown_seconds,
            time_limit_seconds=int(self._race_timeout_seconds),
            participants=participants,
        )
        self._races[race_id] = race
        self._room_races[room.room_id] = race_id
        return race

    def advance_countdown(
        self,
        race_id: str,
        generation: int,
        *,
        now_ns: int,
        started_at_utc: datetime | None = None,
    ) -> CountdownStepEffect | None:
        """Advance COUNTDOWN by 1 step; emits next COUNTDOWN tick or GO."""
        self._assert_owner()
        race = self._races.get(race_id)
        if race is None or race.state is not RaceState.COUNTDOWN or race.generation != generation:
            return None
        if len(race.participants) < MIN_ROOM_PLAYERS:
            return None

        race.countdown_remaining -= 1
        if race.countdown_remaining > 0:
            return CountdownTickEffect(
                race_id=race.race_id,
                room_id=race.room_id,
                seconds=race.countdown_remaining,
                generation=race.generation,
            )

        race.state = RaceState.RACING
        race.go_at_ns = now_ns
        race.started_at_utc = started_at_utc or datetime.now(UTC)
        for participant in race.participants.values():
            participant.state = ParticipantState.RACING
        return RaceStartedEffect(
            race_id=race.race_id,
            room_id=race.room_id,
            time_limit=race.time_limit_seconds,
            generation=race.generation,
        )

    def submit_finish(
        self,
        race_id: str,
        session_id: str,
        content: str,
        *,
        received_at_ns: int,
        finished_at_utc: datetime | None = None,
    ) -> FinishEffect:
        """Validate FINISH, compute score/rank on server, and close race if all terminal."""
        self._assert_owner()
        race = self._races.get(race_id)
        if race is None:
            raise CommandRejected(ErrorCode.INVALID_RACE_ID)
        participant = race.participants.get(session_id)
        if participant is None:
            raise CommandRejected(ErrorCode.INVALID_RACE_ID)
        if participant.state is ParticipantState.COMPLETED:
            raise CommandRejected(ErrorCode.ALREADY_FINISHED)
        if participant.state is ParticipantState.DNF:
            raise CommandRejected(ErrorCode.PARTICIPANT_DNF)
        if race.state is not RaceState.RACING or race.go_at_ns is None:
            raise CommandRejected(ErrorCode.INVALID_STATE)

        duration_ns = received_at_ns - race.go_at_ns
        if duration_ns < 0:
            raise CommandRejected(ErrorCode.INVALID_DURATION)
        duration_ns = max(1, duration_ns)
        if duration_ns > self._race_timeout_ns:
            raise CommandRejected(ErrorCode.RACE_TIMEOUT)

        score = ScoringEngine.calculate(race.text.content, content, duration_ns)
        now_utc = finished_at_utc or datetime.now(UTC)
        rank = race.next_rank
        race.next_rank += 1

        participant.state = ParticipantState.COMPLETED
        participant.correct_chars = score.correct_chars
        participant.rank = rank
        participant.wpm = score.wpm
        participant.accuracy = score.accuracy
        participant.duration_ms = score.duration_ms
        participant.duration_ns = score.duration_ns
        participant.finished_at_utc = now_utc

        race_finished: RaceFinishedEffect | None = None
        if all(p.state in TERMINAL_PARTICIPANT_STATES for p in race.participants.values()):
            race.state = RaceState.FINISHED
            race.generation += 1
            race.ended_at_utc = now_utc
            race.end_reason = "ALL_TERMINAL"
            race_finished = RaceFinishedEffect(
                race_id=race.race_id,
                room_id=race.room_id,
                results=race.to_result_snapshot(),
            )

        return FinishEffect(
            race_id=race.race_id,
            room_id=race.room_id,
            result_item=participant.to_result_item(),
            race_finished=race_finished,
            mistakes=score.mistakes,
        )

    def get_result(self, race_id: str, session_id: str) -> RaceResultSnapshot:
        """Return finished race results for an entitled participant."""
        self._assert_owner()
        race = self._races.get(race_id)
        if race is None:
            raise CommandRejected(ErrorCode.INVALID_RACE_ID)
        participant = race.participants.get(session_id)
        if participant is None or not participant.entitled:
            raise CommandRejected(ErrorCode.FORBIDDEN)
        if race.state is not RaceState.FINISHED:
            raise CommandRejected(ErrorCode.RESULT_NOT_READY)
        return race.to_result_snapshot()

    def handle_member_removed(
        self,
        room_id: str,
        session_id: str,
        *,
        reason: str,
        ended_at_utc: datetime | None = None,
    ) -> MemberLeaveEffect | None:
        """Handle LEAVE or disconnect for a member in a room with a race."""
        self._assert_owner()
        race = self.race_for_room(room_id)
        if race is None or session_id not in race.participants:
            return None

        if race.state is RaceState.COUNTDOWN:
            del race.participants[session_id]
            if len(race.participants) < MIN_ROOM_PLAYERS:
                recipients = tuple(race.participants)
                race.state = RaceState.CANCELLED
                race.generation += 1
                self._room_races.pop(room_id, None)
                return RaceCancelledEffect(
                    race_id=race.race_id,
                    room_id=room_id,
                    reason="INSUFFICIENT_PLAYERS",
                    recipient_session_ids=recipients,
                )
            return None

        participant = race.participants[session_id]
        participant.entitled = False
        if race.state is RaceState.RACING:
            if participant.state is ParticipantState.RACING:
                participant.state = ParticipantState.DNF
                participant.dnf_reason = reason
            if all(p.state in TERMINAL_PARTICIPANT_STATES for p in race.participants.values()):
                race.state = RaceState.FINISHED
                race.generation += 1
                race.ended_at_utc = ended_at_utc or datetime.now(UTC)
                race.end_reason = "ALL_TERMINAL"
                return RaceFinishedEffect(
                    race_id=race.race_id,
                    room_id=room_id,
                    results=race.to_result_snapshot(),
                )
        return None

    def handle_timeout(
        self,
        race_id: str,
        generation: int,
        *,
        ended_at_utc: datetime | None = None,
    ) -> RaceFinishedEffect | None:
        """Finalize remaining RACING participants as DNF when the 180s limit expires."""
        self._assert_owner()
        race = self._races.get(race_id)
        if race is None or race.state is not RaceState.RACING or race.generation != generation:
            return None
        for participant in race.participants.values():
            if participant.state is ParticipantState.RACING:
                participant.state = ParticipantState.DNF
                participant.dnf_reason = "TIMEOUT"
        race.state = RaceState.FINISHED
        race.generation += 1
        race.ended_at_utc = ended_at_utc or datetime.now(UTC)
        race.end_reason = "TIMEOUT"
        return RaceFinishedEffect(
            race_id=race.race_id,
            room_id=race.room_id,
            results=race.to_result_snapshot(),
        )

    def clear_room(self, room_id: str) -> None:
        """Detach finished/cancelled race from room_id (on REPLAY or room close)."""
        self._assert_owner()
        race_id = self._room_races.pop(room_id, None)
        if race_id is not None and race_id in self._races:
            race = self._races[race_id]
            race.generation += 1
