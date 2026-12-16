"""The SQLite store: cached content on one side, limiter, budget and counter state on the other.

The two sides are separate tables on purpose. Cache administration may delete content rows only.
No code path may delete or reset limiter, budget or counter rows except the budget's own
rolling-window pruning.
"""

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

CONTENT_TABLES = ("content",)
CONTROL_TABLES = ("limiter", "budget", "counters")

SCHEMA = """
CREATE TABLE content (
    key            TEXT PRIMARY KEY,
    url            TEXT NOT NULL,
    body           TEXT NOT NULL,
    content_type   TEXT,
    etag           TEXT,
    last_modified  TEXT,
    revid          TEXT,
    fetched_at     REAL NOT NULL,
    ttl_seconds    INTEGER NOT NULL,
    stale_after    REAL NOT NULL
);
CREATE INDEX content_stale_after ON content(stale_after);

CREATE TABLE limiter (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    next_allowed_at REAL NOT NULL
);
INSERT OR IGNORE INTO limiter (id, next_allowed_at) VALUES (1, 0);

CREATE TABLE budget (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    session TEXT NOT NULL,
    at      REAL NOT NULL
);
CREATE INDEX budget_window ON budget(session, at);

CREATE TABLE counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class CacheEntry:
    key: str
    url: str
    body: Any
    content_type: str | None
    etag: str | None
    last_modified: str | None
    revid: str | None
    fetched_at: float
    ttl_seconds: int
    stale_after: float

    @property
    def is_fresh(self) -> bool:
        return time.time() < self.stale_after

    def seconds_remaining(self, now: float | None = None) -> float:
        return self.stale_after - (time.time() if now is None else now)


@dataclass(frozen=True)
class CacheStats:
    content_entries: int
    fresh_entries: int
    expired_entries: int
    oldest_fetched_at: float | None
    newest_fetched_at: float | None
    hits: int
    misses: int
    stale_served: int
    hit_rate: float | None
    db_size_bytes: int


@dataclass(frozen=True)
class PageRequestMetadata:
    key: str
    url: str
    titles: list[str]
    fetched_at: float
    stale_after: float
    aliases: tuple[str, ...] = ()


class Cache:
    """One cache file. Safe to share between threads in one process."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path, timeout=30.0, isolation_level=None, check_same_thread=False
        )
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout = 30000")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._migrate()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @property
    def connection(self) -> sqlite3.Connection:
        """For the etiquette gate, which shares this file's lock and transaction scope."""
        return self._conn

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"{self.path} was written by a newer osrs-lookup (schema {version}); "
                "upgrade the tool"
            )
        with self._lock:
            # Statements run one at a time: executescript() would commit the open transaction.
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for statement in SCHEMA.split(";"):
                    if statement.strip():
                        self._conn.execute(statement)
                self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    # -- content ---------------------------------------------------------------

    def get(self, key: str) -> CacheEntry | None:
        """Return the entry for ``key``, fresh or expired. Expiry is the caller's decision."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT key, url, body, content_type, etag, last_modified, revid,
                       fetched_at, ttl_seconds, stale_after
                FROM content WHERE key = ?
                """,
                (key,),
            ).fetchone()
        if row is None:
            return None
        return CacheEntry(
            key=row[0],
            url=row[1],
            body=json.loads(row[2]),
            content_type=row[3],
            etag=row[4],
            last_modified=row[5],
            revid=row[6],
            fetched_at=row[7],
            ttl_seconds=row[8],
            stale_after=row[9],
        )

    def put(
        self,
        key: str,
        url: str,
        body: Any,
        *,
        fetched_at: float,
        ttl_seconds: int,
        content_type: str | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        revid: str | None = None,
    ) -> CacheEntry:
        entry = CacheEntry(
            key=key,
            url=url,
            body=body,
            content_type=content_type,
            etag=etag,
            last_modified=last_modified,
            revid=revid,
            fetched_at=fetched_at,
            ttl_seconds=ttl_seconds,
            stale_after=fetched_at + ttl_seconds,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO content (key, url, body, content_type, etag, last_modified, revid,
                                     fetched_at, ttl_seconds, stale_after)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    url = excluded.url,
                    body = excluded.body,
                    content_type = excluded.content_type,
                    etag = excluded.etag,
                    last_modified = excluded.last_modified,
                    revid = excluded.revid,
                    fetched_at = excluded.fetched_at,
                    ttl_seconds = excluded.ttl_seconds,
                    stale_after = excluded.stale_after
                """,
                (
                    key,
                    url,
                    json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                    content_type,
                    etag,
                    last_modified,
                    revid,
                    fetched_at,
                    ttl_seconds,
                    entry.stale_after,
                ),
            )
        return entry

    def touch(self, key: str, fetched_at: float) -> None:
        """Renew an entry after the upstream confirmed it is unchanged."""
        with self._lock:
            self._conn.execute(
                """
                UPDATE content
                SET fetched_at = ?,
                    stale_after = ? + ttl_seconds
                WHERE key = ?
                """,
                (fetched_at, fetched_at, key),
            )

    def delete(self, key: str) -> int:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM content WHERE key = ?", (key,))
            return cursor.rowcount

    def clear(self, older_than_seconds: float | None = None, now: float | None = None) -> int:
        """Delete content rows. With ``older_than_seconds``, only rows fetched before that age go.

        Limiter, budget and counter rows are never touched.
        """
        with self._lock:
            if older_than_seconds is None:
                cursor = self._conn.execute("DELETE FROM content")
            else:
                cutoff = (time.time() if now is None else now) - older_than_seconds
                cursor = self._conn.execute("DELETE FROM content WHERE fetched_at < ?", (cutoff,))
            return cursor.rowcount

    def inspect(self, key: str) -> CacheEntry | None:
        return self.get(key)

    def page_request_metadata(self) -> list[PageRequestMetadata]:
        """Read page titles and timestamps from existing responses, without loading their prose."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT key, url, fetched_at, stale_after,
                       (SELECT json_group_array(json_extract(page.value, '$.title'))
                        FROM json_each(content.body, '$.query.pages') AS page
                        WHERE page.type = 'object' AND
                              json_type(page.value, '$.title') = 'text'),
                       json_extract(body, '$.parse.title')
                FROM content WHERE key GLOB 'page:*'
                ORDER BY fetched_at DESC, key
                """
            ).fetchall()
            alias_rows = self._conn.execute(
                """
                SELECT json_extract(body, '$.target_key'), json_extract(body, '$.from')
                FROM content WHERE key GLOB 'page-alias:*'
                ORDER BY fetched_at DESC, key
                """
            ).fetchall()
        aliases_by_target: dict[str, list[str]] = {}
        for target_key, alias_from in alias_rows:
            if isinstance(target_key, str) and isinstance(alias_from, str):
                aliases_by_target.setdefault(target_key, []).append(alias_from)
        entries = []
        for key, url, fetched_at, stale_after, query_titles, parsed_title in rows:
            titles = json.loads(query_titles)
            if isinstance(parsed_title, str):
                titles.append(parsed_title)
            entries.append(
                PageRequestMetadata(
                    key,
                    url,
                    titles,
                    fetched_at,
                    stale_after,
                    tuple(aliases_by_target.get(key, ())),
                )
            )
        return entries

    def page_aliases(self, target_key: str) -> list[str]:
        """Return cached alias titles that point to ``target_key``."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT json_extract(body, '$.from')
                FROM content
                WHERE key GLOB 'page-alias:*' AND json_extract(body, '$.target_key') = ?
                ORDER BY fetched_at DESC, key
                """,
                (target_key,),
            ).fetchall()
        return [row[0] for row in rows if isinstance(row[0], str)]

    def stats(self, now: float | None = None) -> CacheStats:
        current = time.time() if now is None else now
        with self._lock:
            total, fresh = self._conn.execute(
                "SELECT COUNT(*), SUM(stale_after > ?) FROM content", (current,)
            ).fetchone()
            oldest, newest = self._conn.execute(
                "SELECT MIN(fetched_at), MAX(fetched_at) FROM content"
            ).fetchone()
            counters = dict(self._conn.execute("SELECT name, value FROM counters"))
            size = self.path.stat().st_size if self.path.exists() else 0
        total = total or 0
        fresh = fresh or 0
        hits = counters.get("hits", 0)
        lookups = hits + counters.get("misses", 0)
        return CacheStats(
            content_entries=total,
            fresh_entries=fresh,
            expired_entries=total - fresh,
            oldest_fetched_at=oldest,
            newest_fetched_at=newest,
            hits=hits,
            misses=counters.get("misses", 0),
            stale_served=counters.get("stale_served", 0),
            hit_rate=(hits / lookups) if lookups else None,
            db_size_bytes=size,
        )

    # -- control (never cleared by cache administration) -------------------------

    def count(self, name: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM counters WHERE name = ?", (name,)
            ).fetchone()
            return int(row[0]) if row else 0

    def bump(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO counters (name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = value + ?",
                (name, amount, amount),
            )
