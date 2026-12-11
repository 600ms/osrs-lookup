"""The etiquette gate: cross-process request spacing and a rolling-window request budget.

Both live as rows in the cache database, so every process on the machine that uses the same
cache file shares one limiter and one budget. ``admit`` does all of its work inside a single
``BEGIN IMMEDIATE`` transaction, which lets concurrent processes take turns with a short lock
instead of holding it while they wait.

An admission is counted as one upstream request and is always followed by exactly one request
attempt, including each retry during backoff.
"""

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from osrs_lookup.cache import Cache
from osrs_lookup.config import MIN_INTERVAL_FLOOR, Settings
from osrs_lookup.errors import BudgetExhaustedError


@dataclass(frozen=True)
class Admission:
    """Permission to send one request, and how long to wait first."""

    wait_seconds: float
    starts_at: float


@dataclass(frozen=True)
class BudgetStatus:
    used: int
    limit: int
    remaining: int
    window_seconds: float
    window_reset_at: datetime | None
    upstream_requests_total: int


class Gate:
    def __init__(
        self,
        cache: Cache,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._cache = cache
        self._settings = settings
        self._clock = clock
        self._sleep = sleep
        # The floor holds even for a Settings built by hand, not only for loaded settings.
        self._interval = max(settings.min_interval, MIN_INTERVAL_FLOOR)

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def conn(self) -> sqlite3.Connection:
        return self._cache.connection

    @property
    def lock(self) -> threading.RLock:
        return self._cache.lock

    def admit(self) -> Admission:
        """Reserve the next slot and count it against the budget.

        Raises ``BudgetExhaustedError`` with the next request expiry when the budget is spent.
        Nothing is changed in that case, so a spent budget never delays other callers.
        """
        settings = self._settings
        now = self._clock()
        window = settings.window_seconds
        conn = self.conn
        with self.lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM budget WHERE at < ?", (now - window,))
                used = conn.execute(
                    "SELECT COUNT(*) FROM budget WHERE session = ? AND at >= ?",
                    (settings.session, now - window),
                ).fetchone()[0]
                if used >= settings.max_requests:
                    raise BudgetExhaustedError(
                        f"request budget spent: {used} of {settings.max_requests} "
                        f"upstream requests used in the last {settings.window_minutes} minutes",
                        recovery=(
                            "The next slot is not reserved; another caller may use it first. "
                            if settings.max_requests
                            else "The configured request budget is zero. "
                        )
                        + "Cached answers are still served.",
                        reset_at=_reset_time(conn, settings.session, now, window),
                    )

                next_allowed = conn.execute(
                    "SELECT next_allowed_at FROM limiter WHERE id = 1"
                ).fetchone()[0]
                starts_at = max(now, float(next_allowed))
                conn.execute(
                    "UPDATE limiter SET next_allowed_at = ? WHERE id = 1",
                    (starts_at + self._interval,),
                )
                conn.execute(
                    "INSERT INTO budget (session, at) VALUES (?, ?)", (settings.session, now)
                )
                conn.execute(
                    "INSERT INTO counters (name, value) VALUES ('upstream_requests', 1) "
                    "ON CONFLICT(name) DO UPDATE SET value = value + 1"
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return Admission(wait_seconds=max(0.0, starts_at - now), starts_at=starts_at)

    def wait(self, admission: Admission) -> None:
        if admission.wait_seconds > 0:
            self._sleep(admission.wait_seconds)

    def status(self) -> BudgetStatus:
        settings = self._settings
        now = self._clock()
        window = settings.window_seconds
        with self.lock:
            used = self.conn.execute(
                "SELECT COUNT(*) FROM budget WHERE session = ? AND at >= ?",
                (settings.session, now - window),
            ).fetchone()[0]
            reset_at = _reset_time(self.conn, settings.session, now, window)
            total = self._cache.count("upstream_requests")
        return BudgetStatus(
            used=used,
            limit=settings.max_requests,
            remaining=max(0, settings.max_requests - used),
            window_seconds=window,
            window_reset_at=reset_at,
            upstream_requests_total=total,
        )


def _reset_time(
    conn: sqlite3.Connection, session: str, now: float, window: float
) -> datetime | None:
    """When the oldest request inside the window leaves it, a slot opens again."""
    oldest = conn.execute(
        "SELECT MIN(at) FROM budget WHERE session = ? AND at >= ?", (session, now - window)
    ).fetchone()[0]
    if oldest is None:
        return None
    return datetime.fromtimestamp(oldest + window, tz=UTC)
