"""Response bodies shaped like the upstreams return them.

The shapes come from live probes of each API: MediaWiki with ``formatversion=2`` (pages as a
list), the prices API (a mapping list, snapshots nested under ``data``), and Bucket (rows
nested under ``bucket``, errors delivered with HTTP 200).
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2

LOBSTER = 377
ABYSSAL_WHIP = 4151


def mapping_record(item_id: int, name: str, members: bool = False) -> dict[str, Any]:
    return {
        "id": item_id,
        "name": name,
        "members": members,
        "tradeable": True,
        "tradeable_on_ge": True,
        "icon": name.replace(" ", "_") + ".png",
        "value": 1,
        "highalch": 1,
        "lowalch": 0,
        "limit": 1000,
    }


MAPPING = [mapping_record(LOBSTER, "Lobster"), mapping_record(ABYSSAL_WHIP, "Abyssal whip", True)]


def quote(high: int, low: int) -> dict[str, Any]:
    return {
        "highPrice": high,
        "highPriceTime": 1_800_000_000,
        "lowPrice": low,
        "lowPriceTime": 1_800_000_000,
        "highPriceVolume": 10,
        "lowPriceVolume": 10,
    }


def snapshot(prices: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """A prices snapshot: quotes keyed by item id, nested under ``data``."""
    return {"data": {str(item_id): price for item_id, price in prices.items()}}


LATEST = snapshot({LOBSTER: quote(150, 140), ABYSSAL_WHIP: quote(1_500_000, 1_400_000)})


def bucket_rows(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"bucket": list(rows)}


BUCKET_ROW = {
    "page_name": "Lobster",
    "name": "Lobster",
    "item_id": ["377"],
    "members": "no",
    "examine": "This looks tricky to eat.",
}


def bucket_error(message: str = "Invalid field name: nope") -> dict[str, Any]:
    return {"bucketQuery": "...", "error": message}


def revision(
    wikitext: str | None = None, revid: int = 1_234_567, timestamp: str = "2026-12-01T00:00:00Z"
) -> dict[str, Any]:
    return {
        "revid": revid,
        "timestamp": timestamp,
        "slots": {"main": {"content": wikitext or "", "contentmodel": "wikitext"}},
    }


def wiki_page(
    title: str, *, extract: str | None = None, wikitext: str | None = None, **extra: Any
) -> dict[str, Any]:
    page: dict[str, Any] = {"pageid": 7, "ns": 0, "title": title}
    if extract is not None:
        page["extract"] = extract
    page["revisions"] = [revision(wikitext)]
    page.update(extra)
    return page


def pages(*records: dict[str, Any], **query: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"pages": list(records)}
    body.update(query)
    return {"batchcomplete": True, "query": body}


def search_result(*hits: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"search": list(hits)}
    if total is not None:
        body["searchinfo"] = {"totalhits": total}
    return {"batchcomplete": True, "query": body}


def hit(title: str, snippet: str = "", pageid: int = 1) -> dict[str, Any]:
    return {
        "title": title,
        "pageid": pageid,
        "snippet": snippet,
        "timestamp": "2026-12-01T00:00:00Z",
    }


def category_members(*titles: str, more: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "categorymembers": [
            {"pageid": index, "ns": 0, "title": title} for index, title in enumerate(titles, 1)
        ]
    }
    answer: dict[str, Any] = {"batchcomplete": True, "query": body}
    if more:  # MediaWiki puts the continuation at the top level
        answer["continue"] = {"cmcontinue": "next"}
    return answer


def table_pages(*titles: str) -> dict[str, Any]:
    return {
        "query": {
            "allpages": [
                {"pageid": index, "ns": 9592, "title": title}
                for index, title in enumerate(titles, 1)
            ]
        }
    }


def schema_page(title: str, fields: dict[str, Any]) -> dict[str, Any]:
    return {"query": {"pages": [wiki_page(title, wikitext=json.dumps(fields))]}}


def parsed(title: str, **fields: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"title": title, "pageid": 7, "revid": 99}
    body.update(fields)
    return {"parse": body}


def media_error(code: str = "maxlag", info: str = "slow") -> dict[str, Any]:
    return {"error": {"code": code, "info": info}}


class Router:
    """Answer each request from the part of its URL that names the API call it makes."""

    def __init__(self) -> None:
        self._routes: list[tuple[str, Callable[[httpx2.Request], httpx2.Response]]] = []
        self.requests: list[httpx2.Request] = []

    def on(
        self, marker: str, body: Any, status: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        def answer(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(status, json=body, headers=headers)

        self._routes.append((marker, answer))

    def on_raw(self, marker: str, answer: Callable[[httpx2.Request], httpx2.Response]) -> None:
        self._routes.append((marker, answer))

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        url = str(request.url)
        for marker, answer in self._routes:
            if marker in url:
                return answer(request)
        return httpx2.Response(404, json={"error": f"no route for {url}"})


__all__ = [
    "ABYSSAL_WHIP",
    "BUCKET_ROW",
    "LATEST",
    "LOBSTER",
    "MAPPING",
    "Router",
    "bucket_error",
    "bucket_rows",
    "category_members",
    "hit",
    "media_error",
    "mapping_record",
    "pages",
    "parsed",
    "quote",
    "revision",
    "schema_page",
    "search_result",
    "snapshot",
    "table_pages",
    "wiki_page",
]
