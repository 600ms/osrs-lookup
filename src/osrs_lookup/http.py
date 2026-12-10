"""The only code that contacts an upstream.

``UpstreamClient`` enforces the HTTP half of the etiquette contract: the allowed hosts, the
contact ``User-Agent``, gzip, ``maxlag`` on MediaWiki requests, and bounded backoff on 429 and
503. Every request, including each retry, passes through the etiquette gate first.
"""

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx2

from osrs_lookup.errors import RateLimitedError, UpstreamError
from osrs_lookup.etiquette import Gate

ALLOWED_HOSTS = frozenset(
    {"oldschool.runescape.wiki", "prices.runescape.wiki", "api.weirdgloop.org"}
)

RETRY_STATUSES = frozenset({429, 503})
MAX_RETRIES = 3
BACKOFF_CAP_SECONDS = 8.0
# A longer Retry-After is honoured by stopping, not by holding the caller for minutes.
MAX_HONOURED_RETRY_AFTER = 30.0
REQUEST_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class UpstreamResponse:
    status: int
    data: Any
    etag: str | None
    last_modified: str | None
    not_modified: bool


def check_url(url: str) -> str:
    """Refuse anything that is not an https URL on an allowed host."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UpstreamError(f"refused a non-https URL: {url}")
    if parts.hostname not in ALLOWED_HOSTS:
        raise UpstreamError(f"refused a host outside the allowlist: {parts.hostname}")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise UpstreamError(f"refused a URL with credentials or a custom port: {url}")
    return url


def retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """Seconds to wait as asked by ``Retry-After``, given as a delay or an HTTP date."""
    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


def utc(clock: Callable[[], float]) -> datetime:
    return datetime.fromtimestamp(clock(), tz=UTC)


class UpstreamClient:
    def __init__(
        self,
        gate: Gate,
        *,
        transport: httpx2.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        max_retries: int = MAX_RETRIES,
        random_float: Callable[[], float] = random.random,
    ) -> None:
        self._gate = gate
        self._settings = gate.settings
        self._sleep = sleep
        self._clock = clock
        self._max_retries = max_retries
        self._random = random_float
        self._client = httpx2.Client(
            transport=transport,
            timeout=REQUEST_TIMEOUT_SECONDS,
            follow_redirects=False,
        )
        self.requests_sent = 0

    def close(self) -> None:
        self._client.close()

    def _base_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": self._settings.user_agent,
            "Accept-Encoding": "gzip",
            "Accept": "application/json",
        }
        if self._settings.api_token:
            headers["Authorization"] = f"Bearer {self._settings.api_token}"
        return headers

    def get_json(
        self,
        url: str,
        params: Mapping[str, str | int] | None = None,
        *,
        mediawiki: bool = False,
        extra_headers: Mapping[str, str] | None = None,
    ) -> UpstreamResponse:
        """GET a JSON resource. Raises ``RateLimitedError`` when backoff is exhausted."""
        check_url(url)
        query: dict[str, str | int] = dict(params or {})
        if mediawiki:
            query.setdefault("maxlag", "5")
        headers = self._base_headers()
        if extra_headers:
            headers.update(extra_headers)

        attempts = 0
        while True:
            self._gate.wait(self._gate.admit())
            response = self._send(url, query, headers)
            status = response.status_code
            if status not in RETRY_STATUSES:
                break
            asked = retry_after_seconds(response.headers.get("Retry-After"), utc(self._clock))
            if asked is not None and asked > MAX_HONOURED_RETRY_AFTER:
                self._rate_limited(asked)
            if attempts >= self._max_retries:
                self._rate_limited(asked)
            delay = self._backoff_delay(attempts, asked)
            self._sleep(delay)
            attempts += 1
        return self._interpret(response)

    def _send(
        self, url: str, query: dict[str, str | int], headers: dict[str, str]
    ) -> httpx2.Response:
        self.requests_sent += 1
        try:
            return self._client.get(url, params=query, headers=headers)
        except httpx2.HTTPError as exc:
            raise UpstreamError(
                f"could not reach {urlsplit(url).hostname}: {type(exc).__name__}"
            ) from exc

    def _rate_limited(self, asked: float | None) -> None:
        wait = MAX_HONOURED_RETRY_AFTER if asked is None else asked
        until = datetime.fromtimestamp(self._clock() + wait, tz=UTC).isoformat(timespec="seconds")
        raise RateLimitedError(
            "the upstream asked us to slow down (HTTP 429 or 503)",
            recovery=f"Do not retry. The limit lifts at about {until}. "
            "Cached answers are still served.",
        )

    def _backoff_delay(self, attempt: int, asked: float | None) -> float:
        if asked is not None:
            return min(asked, MAX_HONOURED_RETRY_AFTER)
        base = min(BACKOFF_CAP_SECONDS, 2.0**attempt)
        return base * (1.0 + self._random())

    def _interpret(self, response: httpx2.Response) -> UpstreamResponse:
        etag = response.headers.get("ETag")
        last_modified = response.headers.get("Last-Modified")
        status = response.status_code
        if status == 304:
            return UpstreamResponse(304, None, etag, last_modified, not_modified=True)
        if status in RETRY_STATUSES:
            self._rate_limited(
                retry_after_seconds(response.headers.get("Retry-After"), utc(self._clock))
            )
        if 300 <= status < 400:
            raise UpstreamError(
                f"the upstream redirected (HTTP {status}); redirects are not followed"
            )
        if not 200 <= status < 300:
            raise UpstreamError(f"the upstream returned HTTP {status}")
        content_type = response.headers.get("Content-Type", "")
        if "json" not in content_type:
            raise UpstreamError(
                f"the upstream returned {content_type or 'an unknown content type'} instead of JSON"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise UpstreamError("the upstream returned a body that is not valid JSON") from exc
        return UpstreamResponse(status, data, etag, last_modified, not_modified=False)


__all__ = [
    "ALLOWED_HOSTS",
    "UpstreamClient",
    "UpstreamResponse",
    "check_url",
]
