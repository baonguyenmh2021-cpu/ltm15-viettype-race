"""Solo practice lifecycle state machine: COUNTDOWN -> PRACTICING -> COMPLETED/CANCELLED/EXPIRED."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from common.constants import COUNTDOWN_SECONDS, RACE_TIMEOUT_SECONDS
from common.enums import Difficulty, PracticeState, Role, TERMINAL_PRACTICE_STATES
from common.error_codes import ErrorCode
from server.application.command_dispatcher import CommandRejected
from server.business.race.models import TextPassage
from server.business.race.scoring_engine import NANOSECONDS_PER_SECOND, ScoringEngine


@dataclass(frozen=True, slots=True)
class PracticeGhost:
    """Personal-best Ghost benchmark metadata for Solo Practice replay."""

    name: str
    wpm: float
    accuracy: float
    correct_chars: int
    duration_ms: int

    def to_payload(self) -> dict[str, object]:
        return {
            "name": self.name,
            "wpm": self.wpm,
            "accuracy": self.accuracy,
            "correct_chars": self.correct_chars,
            "duration_ms": self.duration_ms,
        }


@dataclass(slots=True)
class PracticeSession:
    """Mutable coordinator-owned state for one active solo practice run."""

    practice_id: str
    session_id: str
    connection_id: str
    role: Role
    account_id: int | None
    text: TextPassage
    state: PracticeState = PracticeState.COUNTDOWN
    countdown_remaining: int = COUNTDOWN_SECONDS
    time_limit_seconds: int = int(RACE_TIMEOUT_SECONDS)
    generation: int = 1
    go_at_ns: int | None = None
    deadline_ns: int | None = None
    started_at_utc: datetime | None = None
    finished_at_utc: datetime | None = None
    ghost: PracticeGhost | None = None


@dataclass(frozen=True, slots=True)
class PracticeCountdownTickEffect:
    practice_id: str
    session_id: str
    connection_id: str
    seconds: int
    generation: int


@dataclass(frozen=True, slots=True)
class PracticeStartedEffect:
    practice_id: str
    session_id: str
    connection_id: str
    time_limit: int
    generation: int


@dataclass(frozen=True, slots=True)
class PracticeTimeoutEffect:
    practice_id: str
    session_id: str
    connection_id: str


@dataclass(frozen=True, slots=True)
class PracticeFinishEffect:
    practice_id: str
    session_id: str
    role: Role
    account_id: int | None
    text_version_id: str
    difficulty: Difficulty
    correct_chars: int
    total_chars: int
    duration_ns: int
    duration_ms: int
    wpm: float
    accuracy: float
    started_at_utc: datetime
    finished_at_utc: datetime
    mistakes: tuple[tuple[str, int], ...] = ()


type PracticeCountdownStepEffect = PracticeCountdownTickEffect | PracticeStartedEffect


class PracticeEngine:
    """Coordinator-owned engine managing Solo Practice sessions."""

    def __init__(
        self,
        *,
        countdown_seconds: int = COUNTDOWN_SECONDS,
        timeout_seconds: float = RACE_TIMEOUT_SECONDS,
        assert_owner: Callable[[], None] = lambda: None,
    ) -> None:
        if type(countdown_seconds) is not int or countdown_seconds < 1:
            raise ValueError("countdown_seconds must be a positive integer.")
        if type(timeout_seconds) not in (int, float) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self._countdown_seconds = countdown_seconds
        self._timeout_seconds = timeout_seconds
        self._timeout_ns = int(timeout_seconds * NANOSECONDS_PER_SECOND)
        self._time_limit_seconds = max(1, round(timeout_seconds))
        self._assert_owner = assert_owner
        self._by_id: dict[str, PracticeSession] = {}
        self._active_by_session: dict[str, str] = {}

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    def active_count(self) -> int:
        self._assert_owner()
        return len(self._active_by_session)

    def active_for_session(self, session_id: str | None) -> PracticeSession | None:
        self._assert_owner()
        if session_id is None:
            return None
        practice_id = self._active_by_session.get(session_id)
        return self._by_id.get(practice_id) if practice_id is not None else None

    def start(
        self,
        *,
        session_id: str,
        connection_id: str,
        role: Role,
        account_id: int | None,
        text: TextPassage,
        ghost: PracticeGhost | None = None,
    ) -> PracticeSession:
        self._assert_owner()
        if session_id in self._active_by_session:
            raise CommandRejected(ErrorCode.PRACTICE_ALREADY_ACTIVE)
        practice_id = str(uuid4())
        session = PracticeSession(
            practice_id=practice_id,
            session_id=session_id,
            connection_id=connection_id,
            role=role,
            account_id=account_id,
            text=text,
            state=PracticeState.COUNTDOWN,
            countdown_remaining=self._countdown_seconds,
            time_limit_seconds=self._time_limit_seconds,
            generation=1,
            ghost=ghost,
        )
        self._by_id[practice_id] = session
        self._active_by_session[session_id] = practice_id
        return session

    def advance_countdown(
        self,
        practice_id: str,
        generation: int,
        *,
        now_ns: int,
        started_at_utc: datetime | None = None,
    ) -> PracticeCountdownStepEffect | None:
        self._assert_owner()
        session = self._by_id.get(practice_id)
        if session is None or session.state is not PracticeState.COUNTDOWN or session.generation != generation:
            return None

        session.countdown_remaining -= 1
        if session.countdown_remaining > 0:
            return PracticeCountdownTickEffect(
                practice_id=session.practice_id,
                session_id=session.session_id,
                connection_id=session.connection_id,
                seconds=session.countdown_remaining,
                generation=session.generation,
            )

        session.state = PracticeState.PRACTICING
        session.go_at_ns = now_ns
        session.deadline_ns = now_ns + self._timeout_ns
        session.started_at_utc = started_at_utc or datetime.now(UTC)
        return PracticeStartedEffect(
            practice_id=session.practice_id,
            session_id=session.session_id,
            connection_id=session.connection_id,
            time_limit=session.time_limit_seconds,
            generation=session.generation,
        )

    def finish(
        self,
        *,
        session_id: str,
        practice_id: str,
        typed_content: str,
        received_at_ns: int,
        finished_at_utc: datetime | None = None,
    ) -> PracticeFinishEffect:
        self._assert_owner()
        session = self._by_id.get(practice_id)
        if session is None or session.session_id != session_id:
            raise CommandRejected(ErrorCode.PRACTICE_NOT_FOUND)
        if session.state in TERMINAL_PRACTICE_STATES:
            raise CommandRejected(ErrorCode.PRACTICE_ALREADY_FINISHED)
        if session.state is not PracticeState.PRACTICING or session.go_at_ns is None:
            raise CommandRejected(ErrorCode.INVALID_STATE)

        duration_ns = received_at_ns - session.go_at_ns
        if duration_ns < 0:
            raise CommandRejected(ErrorCode.INVALID_DURATION)
        duration_ns = max(1, duration_ns)
        if duration_ns > self._timeout_ns:
            session.state = PracticeState.EXPIRED
            session.generation += 1
            self._active_by_session.pop(session_id, None)
            raise CommandRejected(ErrorCode.PRACTICE_TIMEOUT)

        score = ScoringEngine.calculate(session.text.content, typed_content, duration_ns)
        now_utc = finished_at_utc or datetime.now(UTC)
        session.state = PracticeState.COMPLETED
        session.finished_at_utc = now_utc
        session.generation += 1
        self._active_by_session.pop(session_id, None)

        return PracticeFinishEffect(
            practice_id=session.practice_id,
            session_id=session.session_id,
            role=session.role,
            account_id=session.account_id,
            text_version_id=session.text.text_version_id,
            difficulty=session.text.difficulty,
            correct_chars=score.correct_chars,
            total_chars=score.total_chars,
            duration_ns=score.duration_ns,
            duration_ms=score.duration_ms,
            wpm=score.wpm,
            accuracy=score.accuracy,
            started_at_utc=session.started_at_utc or now_utc,
            finished_at_utc=now_utc,
            mistakes=score.mistakes,
        )

    def cancel(self, *, session_id: str, practice_id: str) -> PracticeSession:
        self._assert_owner()
        session = self._by_id.get(practice_id)
        if session is None or session.session_id != session_id:
            raise CommandRejected(ErrorCode.PRACTICE_NOT_FOUND)
        if session.state in TERMINAL_PRACTICE_STATES:
            raise CommandRejected(ErrorCode.PRACTICE_ALREADY_FINISHED)
        session.state = PracticeState.CANCELLED
        session.generation += 1
        self._active_by_session.pop(session_id, None)
        return session

    def cancel_active(self, session_id: str | None) -> PracticeSession | None:
        self._assert_owner()
        session = self.active_for_session(session_id)
        if session is None:
            return None
        session.state = PracticeState.CANCELLED
        session.generation += 1
        self._active_by_session.pop(session.session_id, None)
        return session

    def handle_timeout(self, practice_id: str, generation: int) -> PracticeTimeoutEffect | None:
        self._assert_owner()
        session = self._by_id.get(practice_id)
        if (
            session is None
            or session.state is not PracticeState.PRACTICING
            or session.generation != generation
        ):
            return None
        session.state = PracticeState.EXPIRED
        session.generation += 1
        self._active_by_session.pop(session.session_id, None)
        return PracticeTimeoutEffect(
            practice_id=session.practice_id,
            session_id=session.session_id,
            connection_id=session.connection_id,
        )
