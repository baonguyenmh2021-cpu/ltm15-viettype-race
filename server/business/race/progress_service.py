"""Server-side PROGRESS rate limiting (5/s sliding window) and 200ms RACE snapshots."""

import logging
from collections import deque
from dataclasses import dataclass

from common.constants import MAX_PROGRESS_PER_SECOND, RACE_SNAPSHOT_INTERVAL_SECONDS
from common.enums import ParticipantState, RaceState
from common.models import RaceSnapshot
from server.business.race.models import RaceSession


LOGGER = logging.getLogger(__name__)
NANOSECONDS_PER_SECOND = 1_000_000_000
RACE_BATCH_INTERVAL_NS = int(RACE_SNAPSHOT_INTERVAL_SECONDS * NANOSECONDS_PER_SECOND)


@dataclass(frozen=True, slots=True)
class ProgressRecordOutcome:
    accepted: bool
    reason: str | None = None


class ProgressService:
    """Coordinator-owned rate limiter and RACE snapshot builder."""

    def __init__(self, *, max_per_second: int = MAX_PROGRESS_PER_SECOND) -> None:
        if type(max_per_second) is not int or max_per_second < 1:
            raise ValueError("max_per_second must be a positive integer.")
        self._max_per_second = max_per_second
        self._windows: dict[tuple[str, str], deque[int]] = {}
        self.received_count = 0
        self.accepted_count = 0
        self.dropped_count = 0

    def record_progress(
        self,
        race: RaceSession | None,
        session_id: str,
        correct_chars: int,
        *,
        now_ns: int,
    ) -> ProgressRecordOutcome:
        """Validate and rate-limit one PROGRESS update on the coordinator thread."""
        self.received_count += 1
        if race is None or race.state is not RaceState.RACING:
            return ProgressRecordOutcome(False, "INVALID_STATE")
        participant = race.participants.get(session_id)
        if participant is None or participant.state is not ParticipantState.RACING:
            return ProgressRecordOutcome(False, "PARTICIPANT_NOT_RACING")
        if type(correct_chars) is not int or not 0 <= correct_chars <= race.text.char_count:
            LOGGER.warning(
                "Invalid PROGRESS value: race=%s session=%s correct_chars=%s total=%s",
                race.race_id, session_id, correct_chars, race.text.char_count,
            )
            return ProgressRecordOutcome(False, "OUT_OF_RANGE")

        key = (race.race_id, session_id)
        window = self._windows.setdefault(key, deque())
        cutoff_ns = now_ns - NANOSECONDS_PER_SECOND
        while window and window[0] <= cutoff_ns:
            window.popleft()
        if len(window) >= self._max_per_second:
            self.dropped_count += 1
            LOGGER.warning(
                "PROGRESS rate limit exceeded: race=%s session=%s",
                race.race_id, session_id,
            )
            return ProgressRecordOutcome(False, "RATE_LIMITED")

        window.append(now_ns)
        self.accepted_count += 1
        participant.correct_chars = correct_chars
        return ProgressRecordOutcome(True)

    @staticmethod
    def build_snapshot(race: RaceSession) -> RaceSnapshot:
        """Build a RACE snapshot for every participant in the race."""
        players = tuple(
            participant.to_progress(race.text.char_count)
            for participant in race.participants.values()
        )
        return RaceSnapshot(race_id=race.race_id, players=players)

    def clear_race(self, race_id: str) -> None:
        stale_keys = [key for key in self._windows if key[0] == race_id]
        for key in stale_keys:
            del self._windows[key]
