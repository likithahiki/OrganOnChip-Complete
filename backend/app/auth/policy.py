"""Pure authentication policy helpers (no I/O, no clock access).

Every function takes the current time as a parameter so that behaviour is
deterministic and can be checked against a reference model in tests.

Defaults follow Requirement 4.6: 5 failures within 15 minutes lock the account
for 15 minutes; at most 20 sign-in attempts per client address per minute.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 128

DEFAULT_LOCKOUT_THRESHOLD = 5
DEFAULT_LOCKOUT_WINDOW_S = 15 * 60
DEFAULT_LOCKOUT_DURATION_S = 15 * 60
DEFAULT_RATE_LIMIT_PER_MINUTE = 20
RATE_LIMIT_WINDOW_S = 60


def password_ok(pw: object) -> bool:
    """Return True iff ``pw`` is a string of 10..128 characters (Req 2.9)."""
    return isinstance(pw, str) and PASSWORD_MIN_LENGTH <= len(pw) <= PASSWORD_MAX_LENGTH


def session_valid(
    created: datetime,
    last_seen: datetime,
    now: datetime,
    idle_s: float,
    abs_s: float,
) -> bool:
    """Return True iff the session is neither idle-expired nor too old (Req 3.7).

    A session is expired when it has been idle *longer* than ``idle_s`` or is
    *older* than ``abs_s``; reaching either limit exactly is still valid.
    """
    idle = (now - last_seen).total_seconds()
    age = (now - created).total_seconds()
    return idle <= idle_s and age <= abs_s


@dataclass(frozen=True)
class Attempt:
    """One past sign-in attempt for a single account."""

    at: datetime
    success: bool


@dataclass(frozen=True)
class LockState:
    """Lockout status of one account at a given time."""

    locked: bool
    locked_since: datetime | None
    locked_until: datetime | None
    failures: int  # failures counted in the current window (0 while locked)
    remaining: int  # failures still allowed before a lockout (0 while locked)
    retry_after_s: float  # seconds until sign-in is accepted again (0 if not locked)

    @property
    def retry_after_minutes(self) -> int:
        """Whole minutes until the next attempt is accepted, rounded up (Req 1.5)."""
        return math.ceil(self.retry_after_s / 60) if self.retry_after_s > 0 else 0


class LockoutPolicy:
    """Account lockout model (Req 4.2, 4.3).

    Rules, applied to attempts in time order (attempts after ``now`` ignored):

    * A failure counts toward the threshold while it is less than ``window_s``
      seconds older than the attempt being evaluated.
    * When the counted failures reach ``threshold``, the account is locked from
      that attempt's time for ``lockout_s`` seconds and the count is cleared.
    * Attempts made while locked are rejected and do not count, even with the
      correct password.
    * Successful attempts do not clear earlier failures; only the window does.
    """

    def __init__(
        self,
        threshold: int = DEFAULT_LOCKOUT_THRESHOLD,
        window_s: float = DEFAULT_LOCKOUT_WINDOW_S,
        lockout_s: float = DEFAULT_LOCKOUT_DURATION_S,
    ) -> None:
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        if window_s <= 0 or lockout_s <= 0:
            raise ValueError("window_s and lockout_s must be > 0")
        self.threshold = threshold
        self.window = timedelta(seconds=window_s)
        self.lockout = timedelta(seconds=lockout_s)

    def evaluate(self, attempts: Iterable[Attempt], now: datetime) -> LockState:
        failures: list[datetime] = []
        locked_since: datetime | None = None
        locked_until: datetime | None = None

        for attempt in sorted((a for a in attempts if a.at <= now), key=lambda a: a.at):
            if locked_until is not None and attempt.at < locked_until:
                continue  # rejected while locked; not counted
            failures = [t for t in failures if attempt.at - t < self.window]
            if attempt.success:
                continue
            failures.append(attempt.at)
            if len(failures) >= self.threshold:
                locked_since = attempt.at
                locked_until = attempt.at + self.lockout
                failures = []

        if locked_until is not None and now < locked_until:
            return LockState(
                locked=True,
                locked_since=locked_since,
                locked_until=locked_until,
                failures=0,
                remaining=0,
                retry_after_s=(locked_until - now).total_seconds(),
            )

        counted = sum(1 for t in failures if now - t < self.window)
        return LockState(
            locked=False,
            locked_since=None,
            locked_until=None,
            failures=counted,
            remaining=self.threshold - counted,
            retry_after_s=0.0,
        )


class RateLimiter:
    """Per-client-address sign-in rate limit (Req 4.4).

    ``ip_hits`` are the earlier attempts from one address that were accepted
    for processing (rejected 429 attempts should not be passed in, so the block
    ends once the minute window has passed). A new attempt is allowed iff fewer
    than ``per_minute`` hits lie within the last 60 seconds, i.e. the attempt
    that would exceed the limit is rejected.
    """

    def __init__(self, per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE) -> None:
        if per_minute < 1:
            raise ValueError("per_minute must be >= 1")
        self.per_minute = per_minute
        self.window = timedelta(seconds=RATE_LIMIT_WINDOW_S)

    def _recent(self, ip_hits: Iterable[datetime], now: datetime) -> list[datetime]:
        return sorted(t for t in ip_hits if t <= now and now - t < self.window)

    def allowed(
        self, ip_hits: Iterable[datetime], now: datetime, per_minute: int | None = None
    ) -> bool:
        limit = self.per_minute if per_minute is None else per_minute
        return len(self._recent(ip_hits, now)) < limit

    def retry_after_s(
        self, ip_hits: Iterable[datetime], now: datetime, per_minute: int | None = None
    ) -> float:
        """Seconds until an attempt from this address would be allowed (0 if now)."""
        limit = self.per_minute if per_minute is None else per_minute
        recent = self._recent(ip_hits, now)
        if len(recent) < limit:
            return 0.0
        # The attempt becomes allowed once enough of the oldest hits leave the window.
        oldest_needed = recent[len(recent) - limit]
        return max(0.0, (oldest_needed + self.window - now).total_seconds())


__all__ = [
    "Attempt",
    "DEFAULT_LOCKOUT_DURATION_S",
    "DEFAULT_LOCKOUT_THRESHOLD",
    "DEFAULT_LOCKOUT_WINDOW_S",
    "DEFAULT_RATE_LIMIT_PER_MINUTE",
    "LockState",
    "LockoutPolicy",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "RATE_LIMIT_WINDOW_S",
    "RateLimiter",
    "password_ok",
    "session_valid",
]
