"""The fetch pipeline: cache hits cost nothing, misses are admitted once, failures go stale."""

import httpx2
import pytest

from osrs_lookup.cache import Cache
from osrs_lookup.errors import EXIT_BUDGET_EXHAUSTED, BudgetExhaustedError, UpstreamError
from osrs_lookup.models import Envelope, ErrorBody, Meta
from osrs_lookup.service import Gateway
from tests.conftest import WIKI_API, Clock, make_settings

TTL = 12 * 3600


def test_the_same_lookup_twice_makes_one_upstream_request_then_none(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)

    first = gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True)
    second = gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True)

    assert len(upstream.requests) == 1
    assert first.meta.cached is False and first.meta.upstream_requests == 1
    assert second.meta.cached is True and second.meta.upstream_requests == 0
    assert second.data == first.data
    assert gateway.gate.status().used == 1
    stats = gateway.cache.stats()
    assert (stats.hits, stats.misses) == (1, 1)


def test_a_cache_hit_never_touches_the_limiter(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)
    gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True)
    before = gateway.gate.status().used

    gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True)

    assert gateway.gate.status().used == before == 1


def test_an_expired_entry_is_refetched(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(200, json={"v": 1}))
    upstream.enqueue(httpx2.Response(200, json={"v": 2}))
    gateway, clock, _ = make_gateway(upstream)
    gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)
    clock.advance(61)

    result = gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)

    assert len(upstream.requests) == 2
    assert result.data == {"v": 2} and result.meta.cached is False


def test_refresh_bypasses_the_cache_but_not_the_limiter_or_budget(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)
    gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True)

    result = gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True, refresh=True)

    assert len(upstream.requests) == 2
    assert result.meta.cached is False
    assert gateway.gate.status().used == 2


def test_conditional_revalidation_renews_an_entry_without_a_body(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(200, json={"v": 1}, headers={"ETag": '"abc"'}))
    upstream.enqueue(httpx2.Response(304, headers={"ETag": '"abc"'}))
    gateway, clock, _ = make_gateway(upstream)
    gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)
    clock.advance(61)

    result = gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)

    assert len(upstream.requests) == 2
    assert upstream.header(1, "if-none-match") == '"abc"'
    assert result.data == {"v": 1}
    assert result.meta.cached is True and result.meta.upstream_requests == 1
    assert gateway.cache.get("k").stale_after == pytest.approx(clock() + 60)


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.Response(500),
        httpx2.Response(429, headers={"Retry-After": "600"}),
    ],
)
def test_an_upstream_failure_serves_the_expired_answer_as_stale(
    make_gateway, upstream, failure
) -> None:
    upstream.enqueue(httpx2.Response(200, json={"v": 1}))
    for _ in range(5):
        upstream.enqueue(failure)
    gateway, clock, _ = make_gateway(upstream)
    gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)
    clock.advance(61)

    result = gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)

    assert result.data == {"v": 1}
    assert result.meta.stale is True and result.meta.cached is True
    assert gateway.cache.stats().stale_served == 1


def test_an_upstream_failure_without_a_cached_answer_raises(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(500))
    gateway, _, _ = make_gateway(upstream)

    with pytest.raises(UpstreamError, match="HTTP 500"):
        gateway.fetch("k", WIKI_API, ttl_seconds=TTL, mediawiki=True)


def test_a_spent_budget_serves_the_expired_answer_as_stale(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(200, json={"v": 1}))
    gateway, clock, _ = make_gateway(upstream)
    gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)
    for index in range(19):  # spend the rest of the default budget of 20
        gateway.fetch(f"other-{index}", WIKI_API, ttl_seconds=TTL, mediawiki=True)
    clock.advance(61)
    requests_before = len(upstream.requests)

    result = gateway.fetch("k", WIKI_API, ttl_seconds=60, mediawiki=True)

    assert result.meta.stale is True and result.meta.upstream_requests == 0
    assert len(upstream.requests) == requests_before


def test_a_spent_budget_without_a_cached_answer_is_terminal(tmp_path, upstream) -> None:
    path = tmp_path / "cache.db"
    gateway = Gateway(
        make_settings(path, max_requests=2),
        cache=Cache(path),
        transport=upstream.transport(),
        clock=Clock(),
        sleep=lambda seconds: None,
    )
    gateway.fetch("a", WIKI_API, ttl_seconds=TTL, mediawiki=True)
    gateway.fetch("b", WIKI_API, ttl_seconds=TTL, mediawiki=True)

    with pytest.raises(BudgetExhaustedError) as excinfo:
        gateway.fetch("c", WIKI_API, ttl_seconds=TTL, mediawiki=True)

    assert excinfo.value.exit_code == EXIT_BUDGET_EXHAUSTED
    assert excinfo.value.reset_at is not None
    assert len(upstream.requests) == 2


def test_the_envelope_reports_terminal_errors_without_looking_retryable() -> None:
    try:
        raise BudgetExhaustedError("spent", recovery="wait", reset_at=None)
    except BudgetExhaustedError as error:
        envelope = Envelope.failure(error)

    assert envelope.ok is False and envelope.data is None and envelope.schema_version == 1
    assert envelope.error == ErrorBody(
        code="budget_exhausted", message="spent", retryable=False, recovery="wait", reset_at=None
    )
    assert Envelope.success({"a": 1}, Meta(cached=True)).ok is True
