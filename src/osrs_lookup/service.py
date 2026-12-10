"""The service layer. The CLI and the MCP tools call these functions and nothing lower."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2

from osrs_lookup.cache import Cache
from osrs_lookup.config import Settings
from osrs_lookup.errors import GatewayError
from osrs_lookup.etiquette import Gate
from osrs_lookup.http import UpstreamClient
from osrs_lookup.models import Meta, iso_utc


@dataclass(frozen=True)
class FetchResult:
    data: Any
    meta: Meta


class Gateway:
    def __init__(
        self,
        settings: Settings,
        *,
        cache: Cache | None = None,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        backoff_sleep: Callable[[float], None] | None = None,
    ) -> None:
        """``sleep`` waits for a rate-limiter slot; ``backoff_sleep`` waits out a 429 or 503."""
        self.settings = settings
        self.cache = cache if cache is not None else Cache(settings.cache_path)
        self._clock = clock
        self.gate = Gate(self.cache, settings, clock=clock, sleep=sleep)
        self.client = UpstreamClient(
            self.gate,
            transport=transport,
            sleep=backoff_sleep if backoff_sleep is not None else sleep,
            clock=clock,
        )

    def close(self) -> None:
        self.client.close()
        self.cache.close()

    def fetch(
        self,
        key: str,
        url: str,
        *,
        ttl_seconds: int,
        params: dict[str, str | int] | None = None,
        mediawiki: bool = False,
        refresh: bool = False,
        revid: str | None = None,
        validate: Callable[[Any], None] | None = None,
    ) -> FetchResult:
        """Return the cached answer, or fetch it once and cache it.

        A fresh cache hit contacts neither the gate nor the upstream. A miss is admitted by the
        gate, sent as a conditional request when the old entry has a validator, and stored.
        When the upstream fails and an old entry exists, the old answer is served as stale.

        ``validate`` rejects an answer that arrived with HTTP 200 but is not usable, such as
        an API error object. A rejected answer is never cached.
        """
        now = self._clock()
        entry = self.cache.get(key)
        if entry is not None and entry.stale_after > now and not refresh:
            self.cache.bump("hits")
            return FetchResult(entry.body, self._meta(entry, cached=True))

        self.cache.bump("misses")
        validators: dict[str, str] = {}
        if entry is not None:
            if entry.etag:
                validators["If-None-Match"] = entry.etag
            if entry.last_modified:
                validators["If-Modified-Since"] = entry.last_modified

        sent_before = self.client.requests_sent
        try:
            response = self.client.get_json(
                url, params, mediawiki=mediawiki, extra_headers=validators
            )
            if validate is not None and not response.not_modified:
                validate(response.data)
        except GatewayError:
            if entry is None:
                raise
            self.cache.bump("stale_served")
            meta = self._meta(entry, cached=True)
            meta.stale = True
            meta.upstream_requests = self.client.requests_sent - sent_before
            return FetchResult(entry.body, meta)

        upstream_requests = self.client.requests_sent - sent_before
        now = self._clock()
        if response.not_modified:
            self.cache.touch(key, now)
            entry = self.cache.get(key)
            body = entry.body if entry is not None else None
            meta = self._meta(entry, cached=True, fetched_at=now)
            meta.upstream_requests = upstream_requests
            return FetchResult(body, meta)

        entry = self.cache.put(
            key,
            # The full request URL, so an inspected entry says which request produced it.
            str(httpx2.URL(url, params=params or {})),
            response.data,
            fetched_at=now,
            ttl_seconds=ttl_seconds,
            content_type="application/json",
            etag=response.etag,
            last_modified=response.last_modified,
            revid=revid,
        )
        meta = self._meta(entry, cached=False)
        meta.upstream_requests = upstream_requests
        return FetchResult(response.data, meta)

    @staticmethod
    def _meta(entry: Any, *, cached: bool, fetched_at: float | None = None) -> Meta:
        when = fetched_at if fetched_at is not None else (entry.fetched_at if entry else None)
        return Meta(cached=cached, fetched_at=iso_utc(when) if when is not None else None)


__all__ = ["FetchResult", "Gateway"]
