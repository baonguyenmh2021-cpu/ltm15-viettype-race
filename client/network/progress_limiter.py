"""Client-side PROGRESS coalescer and rate limiter (max 5 messages/second)."""

import time
from collections.abc import Callable

from common.constants import PROGRESS_MIN_INTERVAL_SECONDS


class ProgressLimiter:
    """Coalesce typed progress updates and enforce the 200ms send interval."""

    def __init__(
        self,
        *,
        min_interval_seconds: float = PROGRESS_MIN_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if min_interval_seconds <= 0:
            raise ValueError("min_interval_seconds must be positive.")
        self._min_interval = min_interval_seconds
        self._clock = clock
        self._last_sent_chars: int = 0
        self._last_sent_at: float | None = None
        self._pending_chars: int | None = None
        self._stopped = False

    @property
    def has_pending(self) -> bool:
        return (
            not self._stopped
            and self._pending_chars is not None
            and self._pending_chars != self._last_sent_chars
        )

    def update(self, correct_chars: int, *, now: float | None = None) -> int | None:
        """Record latest correct_chars; return value to send now, or None if deferred."""
        if self._stopped:
            return None
        current_time = self._clock() if now is None else now
        if correct_chars == self._last_sent_chars:
            self._pending_chars = None
            return None
        if (
            self._last_sent_at is None
            or (current_time - self._last_sent_at) >= self._min_interval
        ):
            self._last_sent_chars = correct_chars
            self._last_sent_at = current_time
            self._pending_chars = None
            return correct_chars
        self._pending_chars = correct_chars
        return None

    def flush(self, *, now: float | None = None) -> int | None:
        """Return buffered latest progress if interval elapsed and value changed."""
        if self._stopped or self._pending_chars is None:
            return None
        if self._pending_chars == self._last_sent_chars:
            self._pending_chars = None
            return None
        current_time = self._clock() if now is None else now
        if (
            self._last_sent_at is not None
            and (current_time - self._last_sent_at) < self._min_interval
        ):
            return None
        value = self._pending_chars
        self._last_sent_chars = value
        self._last_sent_at = current_time
        self._pending_chars = None
        return value

    def stop(self) -> None:
        """Stop sending progress once FINISH is initiated."""
        self._stopped = True
        self._pending_chars = None
