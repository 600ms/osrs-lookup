"""The cache store: persistence, and the isolation of content from limiter and budget state."""

import json
import sqlite3

import pytest

from osrs_lookup.cache import SCHEMA_VERSION, Cache
from osrs_lookup.errors import BudgetExhaustedError
from osrs_lookup.etiquette import Gate
from tests.conftest import make_settings


def open_raw(path) -> sqlite3.Connection:
    return sqlite3.connect(path)


def test_put_and_get_round_trip_and_persistence_across_reopen(tmp_path) -> None:
    path = tmp_path / "cache.db"
    cache = Cache(path)
    cache.put("k", "https://example.com/k", {"a": [1, 2, "x"]}, fetched_at=100.0, ttl_seconds=60)
    cache.close()

    reopened = Cache(path)
    entry = reopened.get("k")
    assert entry is not None
    assert entry.body == {"a": [1, 2, "x"]}
    assert (
        entry.stale_after == 160.0
        and entry.ttl_seconds == 60
        and entry.url == "https://example.com/k"
    )
    reopened.close()


def test_body_is_stored_as_plain_json_text(tmp_path) -> None:
    path = tmp_path / "cache.db"
    cache = Cache(path)
    cache.put("k", "https://example.com/k", {"a": 1}, fetched_at=100.0, ttl_seconds=60)
    cache.close()
    raw = open_raw(path).execute("SELECT body FROM content").fetchone()[0]
    assert json.loads(raw) == {"a": 1}


def test_put_replaces_an_existing_entry(tmp_path) -> None:
    cache = Cache(tmp_path / "cache.db")
    cache.put("k", "https://example.com/k", 1, fetched_at=100.0, ttl_seconds=60)
    cache.put("k", "https://example.com/k", 2, fetched_at=200.0, ttl_seconds=60)
    assert cache.get("k").body == 2
    assert cache.stats(now=300.0).content_entries == 1
    cache.close()


def test_schema_is_versioned_and_reopening_does_not_recreate(tmp_path) -> None:
    path = tmp_path / "cache.db"
    cache = Cache(path)
    assert open_raw(path).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    cache.close()
    Cache(path).close()
    conn = open_raw(path)
    assert conn.execute("SELECT COUNT(*) FROM limiter").fetchone()[0] == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_stats_report_counts_and_hit_rate(tmp_path) -> None:
    cache = Cache(tmp_path / "cache.db")
    cache.put("fresh", "https://example.com/a", 1, fetched_at=1_000.0, ttl_seconds=60)
    cache.put("old", "https://example.com/b", 2, fetched_at=10.0, ttl_seconds=60)
    cache.bump("hits", 3)
    cache.bump("misses", 1)
    cache.bump("stale_served", 2)

    stats = cache.stats(now=1_030.0)

    assert (stats.content_entries, stats.fresh_entries, stats.expired_entries) == (2, 1, 1)
    assert (stats.hits, stats.misses, stats.stale_served) == (3, 1, 2)
    assert stats.hit_rate == 0.75
    assert (stats.oldest_fetched_at, stats.newest_fetched_at) == (10.0, 1_000.0)
    cache.close()


def test_stats_with_no_lookups_has_no_hit_rate(tmp_path) -> None:
    cache = Cache(tmp_path / "cache.db")
    assert cache.stats().hit_rate is None
    cache.close()


def _populated_cache(tmp_path, **gate_settings) -> Cache:
    """A cache with content on one side and limiter, budget and counter rows on the other."""
    cache = Cache(tmp_path / "cache.db")
    cache.put("a", "https://example.com/a", {"n": 1}, fetched_at=10.0, ttl_seconds=60)
    cache.put("b", "https://example.com/b", {"n": 2}, fetched_at=1_000.0, ttl_seconds=60)
    settings = make_settings(tmp_path / "cache.db", **gate_settings)
    gate = Gate(cache, settings, clock=lambda: 1_000.0)
    for _ in range(3):
        gate.admit()
    cache.bump("hits", 5)
    return cache


def test_clear_removes_content_only_and_leaves_limiter_and_budget_state(tmp_path) -> None:
    cache = _populated_cache(tmp_path)
    before = open_raw(cache.path)

    removed = cache.clear(now=2_000.0)

    after = open_raw(cache.path)
    assert removed == 2
    assert after.execute("SELECT COUNT(*) FROM content").fetchone()[0] == 0
    assert after.execute("SELECT next_allowed_at FROM limiter WHERE id = 1").fetchone() == (
        before.execute("SELECT next_allowed_at FROM limiter WHERE id = 1").fetchone()
    )
    assert after.execute("SELECT COUNT(*) FROM budget").fetchone()[0] == 3
    assert after.execute("SELECT session, at FROM budget ORDER BY id").fetchall() == (
        before.execute("SELECT session, at FROM budget ORDER BY id").fetchall()
    )
    assert cache.count("hits") == 5 and cache.count("upstream_requests") == 3


def test_clearing_the_cache_does_not_reset_the_budget(tmp_path) -> None:
    cache = _populated_cache(tmp_path, max_requests=3)
    cache.clear(now=2_000.0)
    gate = Gate(cache, make_settings(tmp_path / "cache.db", max_requests=3), clock=lambda: 1_100.0)

    # Three of three requests are used and still inside the window. Clearing content
    # bought nothing back.
    with pytest.raises(BudgetExhaustedError, match="budget spent"):
        gate.admit()


def test_clear_with_an_age_keeps_newer_entries(tmp_path) -> None:
    cache = _populated_cache(tmp_path)

    removed = cache.clear(older_than_seconds=500.0, now=1_100.0)

    assert removed == 1
    assert cache.get("a") is None and cache.get("b") is not None
    assert open_raw(cache.path).execute("SELECT COUNT(*) FROM budget").fetchone()[0] == 3


def test_delete_removes_one_content_row(tmp_path) -> None:
    cache = _populated_cache(tmp_path)
    assert cache.delete("a") == 1
    assert cache.delete("a") == 0
    assert cache.get("b") is not None


def test_touch_renews_an_entry_after_a_not_modified_response(tmp_path) -> None:
    cache = _populated_cache(tmp_path)
    cache.touch("a", fetched_at=2_000.0)
    entry = cache.get("a")
    assert entry.fetched_at == 2_000.0
    assert entry.stale_after == 2_060.0
    assert entry.ttl_seconds == 60
