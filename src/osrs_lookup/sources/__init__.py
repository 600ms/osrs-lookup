"""Upstream sources: hosts, cache lifetimes, and the request shapes of each API."""

import hashlib
import json

WIKI_API = "https://oldschool.runescape.wiki/api.php"
PRICES_API = "https://prices.runescape.wiki/api/v1/osrs"

HOUR = 3600
MINUTE = 60

# How long an answer from each source stays fresh in the cache.
TTL_SECONDS = {
    "prices_mapping": 24 * HOUR,
    "prices_latest": 2 * MINUTE,
    "prices_5m": 5 * MINUTE,
    "prices_1h": 30 * MINUTE,
    "page": 12 * HOUR,
    "bucket": 12 * HOUR,
    "bucket_tables": 24 * HOUR,
    "bucket_schema": 24 * HOUR,
    "search": 6 * HOUR,
    "category": 6 * HOUR,
}


def cache_key(prefix: str, *parts: object) -> str:
    """A stable cache key: a readable prefix plus a digest of the request that produced it.

    Two requests with the same parameters always share a key, whatever their order.
    """
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"{prefix}:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:16]}"


__all__ = ["PRICES_API", "TTL_SECONDS", "WIKI_API", "cache_key"]
