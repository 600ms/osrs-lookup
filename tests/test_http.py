"""HTTP hygiene: headers, the allowlist, and bounded backoff that ends in a terminal error."""

import httpx2
import pytest

from osrs_lookup.errors import EXIT_RATE_LIMITED, RateLimitedError, UpstreamError
from tests.conftest import TEST_USER_AGENT, WIKI_API, FakeUpstream, make_settings

RATE_LIMITED = httpx2.Response(429, headers={"Retry-After": "2"})
UNAVAILABLE = httpx2.Response(503, headers={"Retry-After": "3"})


def test_every_request_carries_the_etiquette_headers(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)
    gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert upstream.header(0, "user-agent") == TEST_USER_AGENT
    assert upstream.header(0, "accept-encoding") == "gzip"
    assert upstream.header(0, "accept") == "application/json"
    assert upstream.urls == ["https://prices.runescape.wiki/api/v1/osrs/latest"]


def test_mediawiki_requests_carry_maxlag_and_others_do_not(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)
    gateway.client.get_json(WIKI_API, {"action": "query"}, mediawiki=True)
    gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/1h")

    assert "maxlag=5" in upstream.urls[0]
    assert "maxlag" not in upstream.urls[1]


def test_query_parameters_are_sent(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)
    gateway.client.get_json(WIKI_API, {"action": "query", "titles": "Raw lobster"}, mediawiki=True)
    assert "titles=Raw+lobster" in upstream.urls[0]


@pytest.mark.parametrize(
    "url",
    [
        "http://oldschool.runescape.wiki/api.php",
        "https://oldschool.runescape.wiki.example.com/api.php",
        "https://example.com/api.php",
        "https://user:pass@oldschool.runescape.wiki/api.php",
        "https://oldschool.runescape.wiki:8443/api.php",
        "file:///etc/passwd",
    ],
)
def test_anything_outside_the_allowlist_is_refused_before_the_network(
    make_gateway, upstream, url: str
) -> None:
    gateway, _, _ = make_gateway(upstream)
    with pytest.raises(UpstreamError, match="refused"):
        gateway.client.get_json(url)
    assert upstream.requests == []
    assert gateway.client.requests_sent == 0


def test_a_redirect_is_not_followed(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(302, headers={"Location": "https://example.com/elsewhere"}))
    gateway, _, _ = make_gateway(upstream)
    with pytest.raises(UpstreamError, match="redirect"):
        gateway.client.get_json(WIKI_API, mediawiki=True)
    assert len(upstream.requests) == 1


def test_rate_limit_response_is_retried_after_the_asked_delay(make_gateway, upstream) -> None:
    upstream.enqueue(RATE_LIMITED)
    gateway, _, sleeps = make_gateway(upstream)

    response = gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert response.status == 200
    assert len(upstream.requests) == 2
    assert sleeps == [2.0]
    assert gateway.gate.status().used == 2  # the retry was rate limited and budgeted too


def test_rate_limit_response_without_retry_after_backs_off_with_jitter(
    make_gateway, upstream
) -> None:
    upstream.enqueue(httpx2.Response(503))
    gateway, _, sleeps = make_gateway(upstream)

    gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert len(sleeps) == 1
    assert 1.0 <= sleeps[0] <= 2.0


def test_backoff_is_bounded(make_gateway, upstream) -> None:
    for _ in range(5):
        upstream.enqueue(httpx2.Response(429))
    gateway, _, sleeps = make_gateway(upstream)
    gateway.client._random = lambda: 0.0

    with pytest.raises(RateLimitedError):
        gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert len(upstream.requests) == 4  # the first attempt and three retries
    assert sleeps == [1.0, 2.0, 4.0]
    # Without a Retry-After the delay doubles per retry and stops at the cap.
    assert gateway.client._backoff_delay(3, None) == 8.0
    assert gateway.client._backoff_delay(6, None) == 8.0
    # A Retry-After is honoured exactly.
    assert gateway.client._backoff_delay(0, 7.5) == 7.5


def test_exhausted_backoff_is_terminal_and_says_do_not_retry(make_gateway, upstream) -> None:
    for _ in range(10):
        upstream.enqueue(RATE_LIMITED)
    gateway, _, sleeps = make_gateway(upstream)

    with pytest.raises(RateLimitedError) as excinfo:
        gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert len(upstream.requests) == 4
    assert len(sleeps) == 3
    error = excinfo.value
    assert error.exit_code == EXIT_RATE_LIMITED
    assert error.retryable is False
    assert error.recovery is not None and error.recovery.startswith("Do not retry")


def test_a_long_retry_after_stops_immediately_instead_of_holding_the_caller(
    make_gateway, upstream
) -> None:
    upstream.enqueue(httpx2.Response(429, headers={"Retry-After": "120"}))
    gateway, _, sleeps = make_gateway(upstream)

    with pytest.raises(RateLimitedError) as excinfo:
        gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert len(upstream.requests) == 1
    assert sleeps == []
    assert excinfo.value.retryable is False


def test_http_date_retry_after_is_understood(make_gateway, upstream) -> None:
    upstream.enqueue(
        httpx2.Response(
            429,
            headers={"Retry-After": "Thu, 01 Jan 1970 00:00:20 GMT"},
        )
    )
    gateway, _, sleeps = make_gateway(upstream)
    gateway.client._clock = lambda: 0.0

    gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")

    assert sleeps == [20.0]


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(500),
        httpx2.Response(404),
        httpx2.Response(200, text="<html>not an API</html>", headers={"Content-Type": "text/html"}),
        httpx2.Response(200, text="not json", headers={"Content-Type": "application/json"}),
    ],
)
def test_unusable_responses_are_upstream_errors(make_gateway, upstream, response) -> None:
    upstream.enqueue(response)
    gateway, _, _ = make_gateway(upstream)
    with pytest.raises(UpstreamError):
        gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")


def test_transport_failures_are_upstream_errors(make_gateway) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    gateway, _, sleeps = make_gateway(FakeUpstream(refuse))
    with pytest.raises(UpstreamError, match="ConnectError"):
        gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")
    assert gateway.client.requests_sent == 1


def test_not_modified_is_reported(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(304, headers={"ETag": '"abc"'}))
    gateway, _, _ = make_gateway(upstream)
    response = gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")
    assert response.not_modified is True and response.data is None


def test_conditional_headers_are_forwarded(make_gateway, upstream) -> None:
    upstream.enqueue(httpx2.Response(304))
    gateway, _, _ = make_gateway(upstream)
    gateway.client.get_json(
        "https://prices.runescape.wiki/api/v1/osrs/latest",
        extra_headers={"If-None-Match": '"abc"'},
    )
    assert upstream.header(0, "if-none-match") == '"abc"'


def test_api_token_is_sent_as_a_bearer_header(tmp_path, make_gateway, upstream) -> None:
    settings = make_settings(tmp_path / "cache.db", api_token="secret-token")
    gateway, _, _ = make_gateway(upstream, settings=settings)
    gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")
    assert upstream.header(0, "authorization") == "Bearer secret-token"


def test_auth_header_is_absent_without_a_token(make_gateway, upstream) -> None:
    gateway, _, _ = make_gateway(upstream)
    gateway.client.get_json("https://prices.runescape.wiki/api/v1/osrs/latest")
    assert upstream.header(0, "authorization") is None
