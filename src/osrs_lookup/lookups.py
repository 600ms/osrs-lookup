"""The lookups. The CLI and the MCP tools call these functions and return their envelopes."""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from osrs_lookup.cache import CacheEntry
from osrs_lookup.errors import (
    BucketUnavailableError,
    GatewayError,
    UpstreamError,
    UsageError,
)
from osrs_lookup.models import Envelope, Meta, iso_utc
from osrs_lookup.service import FetchResult, Gateway
from osrs_lookup.sources import PRICES_API, TTL_SECONDS, WIKI_API, cache_key
from osrs_lookup.sources import bucket as bucket_source
from osrs_lookup.sources import mediawiki as wiki
from osrs_lookup.sources import prices as prices_source

DEFAULT_SEARCH_LIMIT = 10
DEFAULT_CATEGORY_LIMIT = 50
DEFAULT_CACHE_FIND_LIMIT = 10
MAX_CACHE_FIND_LIMIT = 50


@dataclass
class Tally:
    """Meta for one lookup, which may have combined several cached or fetched parts."""

    upstream_requests: int = 0
    cached: bool = True
    stale: bool = False
    degraded: bool = False
    newest: datetime | None = None

    def add(self, result: FetchResult) -> None:
        meta = result.meta
        self.upstream_requests += meta.upstream_requests
        self.cached = self.cached and meta.cached
        self.stale = self.stale or meta.stale
        if meta.fetched_at is not None and (self.newest is None or meta.fetched_at > self.newest):
            self.newest = meta.fetched_at

    def meta(self) -> Meta:
        return Meta(
            cached=self.cached,
            fetched_at=self.newest,
            upstream_requests=self.upstream_requests,
            stale=self.stale,
            degraded=self.degraded,
        )


def _unique(values: Iterable[str]) -> list[str]:
    """Strip each value, drop the ones left empty, and keep first-seen order."""
    seen: dict[str, None] = {}
    for value in values:
        stripped = value.strip()
        if stripped:
            seen.setdefault(stripped, None)
    return list(seen)


def _chunks(values: list[str], size: int) -> list[list[str]]:
    return [values[start : start + size] for start in range(0, len(values), size)]


def _require(condition: object, message: str) -> None:
    if not condition:
        raise UsageError(message)


# -- prices ---------------------------------------------------------------------


def prices(
    gateway: Gateway,
    endpoint: str,
    *,
    ids: Sequence[int] = (),
    names: Sequence[str] = (),
    refresh: bool = False,
) -> Envelope:
    if endpoint not in prices_source.ENDPOINTS:
        raise UsageError(
            f"unknown prices endpoint {endpoint!r}: use one of "
            + ", ".join(prices_source.ENDPOINTS)
        )
    ids = sorted({int(value) for value in ids})
    names = _unique(names)
    tally = Tally()
    mapping = _mapping(
        gateway, refresh, tally, needed=bool(names) or endpoint == prices_source.MAPPING
    )
    if mapping is None:  # an id-only lookup does not spend a request on the item names
        mapping = []

    if endpoint == prices_source.MAPPING:
        id_set = set(ids)
        folded_names = {name.casefold() for name in names}
        records = [
            record for record in mapping if _mapping_record_matches(record, id_set, folded_names)
        ]
        data = {"endpoint": endpoint, "items": records}
        if names:
            known = {str(record["name"]).casefold() for record in mapping}
            unresolved = [name for name in names if name.casefold() not in known]
            if unresolved:
                data["unresolved_names"] = unresolved
                suggestions = prices_source.suggest(mapping, unresolved)
                if suggestions:
                    data["name_suggestions"] = suggestions
        return Envelope.success(data, tally.meta())

    by_id = {int(record["id"]): record for record in mapping}
    wanted: set[int] | None = set(ids) or None
    unresolved: list[str] = []
    if names:
        name_ids, unresolved = prices_source.resolve(mapping, names)
        wanted = (wanted or set()) | set(name_ids)

    result = gateway.fetch(
        f"prices:{endpoint}",
        f"{PRICES_API}/{endpoint}",
        ttl_seconds=TTL_SECONDS[prices_source.ENDPOINT_TTLS[endpoint]],
        refresh=refresh,
        validate=prices_source.check_snapshot,
    )
    tally.add(result)
    items = []
    for key, quote in result.data["data"].items():
        item_id = int(key)
        if wanted is not None and item_id not in wanted:
            continue
        record = by_id.get(item_id, {})
        items.append(
            {
                "id": item_id,
                "name": record.get("name"),
                "members": record.get("members"),
                **quote,
            }
        )
    data = {"endpoint": endpoint, "items": items}
    if unresolved:
        data["unresolved_names"] = unresolved
        suggestions = prices_source.suggest(mapping, unresolved)
        if suggestions:
            data["name_suggestions"] = suggestions
    return Envelope.success(data, tally.meta())


def _mapping(gateway: Gateway, refresh: bool, tally: Tally, *, needed: bool) -> list[dict] | None:
    """The item mapping, fetched only when the lookup needs it or it is already cached."""
    cached = gateway.cache.get("prices:mapping")
    now = gateway._clock()
    if not needed and not refresh and (cached is None or cached.seconds_remaining(now=now) <= 0):
        return None
    result = gateway.fetch(
        "prices:mapping",
        f"{PRICES_API}/{prices_source.MAPPING}",
        ttl_seconds=TTL_SECONDS["prices_mapping"],
        refresh=refresh,
        validate=prices_source.check_mapping,
    )
    tally.add(result)
    return result.data


def _mapping_record_matches(record: dict, ids: set[int], folded_names: set[str]) -> bool:
    if not ids and not folded_names:
        return True
    return int(record["id"]) in ids or str(record["name"]).casefold() in folded_names


# -- search and categories -------------------------------------------------------


def search(
    gateway: Gateway, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT, refresh: bool = False
) -> Envelope:
    _require(query.strip(), "a search needs a query")
    _require(1 <= limit <= wiki.MAX_LIMIT, f"--limit must be between 1 and {wiki.MAX_LIMIT}")
    result = gateway.fetch(
        cache_key("search", query, limit),
        WIKI_API,
        ttl_seconds=TTL_SECONDS["search"],
        params=wiki.search_params(query, limit),
        mediawiki=True,
        refresh=refresh,
        validate=wiki.check_media_response,
    )
    tally = Tally()
    tally.add(result)
    hits, total = wiki.clean_search_results(result.data)
    return Envelope.success({"query": query, "total_hits": total, "results": hits}, tally.meta())


def category(
    gateway: Gateway, name: str, *, limit: int = DEFAULT_CATEGORY_LIMIT, refresh: bool = False
) -> Envelope:
    _require(name.strip(), "a category lookup needs a name")
    _require(1 <= limit <= wiki.MAX_LIMIT, f"--limit must be between 1 and {wiki.MAX_LIMIT}")
    params = wiki.category_params(name.strip(), limit)
    result = gateway.fetch(
        cache_key("category", params),
        WIKI_API,
        ttl_seconds=TTL_SECONDS["category"],
        params=params,
        mediawiki=True,
        refresh=refresh,
        validate=wiki.check_media_response,
    )
    tally = Tally()
    tally.add(result)
    members = [
        {"pageid": member.get("pageid"), "ns": member.get("ns"), "title": member.get("title")}
        for member in result.data.get("query", {}).get("categorymembers", [])
    ]
    data = {
        "category": params["cmtitle"],
        "members": members,
        "more_pages": "continue" in result.data,
    }
    return Envelope.success(data, tally.meta())


# -- pages -----------------------------------------------------------------------


def _page_cache_key(title: str, *, wikitext: bool, intro: bool, imageinfo: bool) -> str:
    return cache_key("page", wikitext, intro, imageinfo, title)


def _page_alias_key(title: str, *, wikitext: bool, intro: bool, imageinfo: bool) -> str:
    return cache_key("page-alias", wikitext, intro, imageinfo, title)


def _lookup_cached_page(
    gateway: Gateway,
    title: str,
    *,
    wikitext: bool,
    intro: bool,
    imageinfo: bool,
) -> tuple[CacheEntry | None, str | None, str | None]:
    """Return ``(entry, requested_as, alias_key)`` for one cached page if present."""
    entry = gateway.cache.get(
        _page_cache_key(title, wikitext=wikitext, intro=intro, imageinfo=imageinfo)
    )
    if entry is not None:
        return entry, None, None
    alias_key = _page_alias_key(title, wikitext=wikitext, intro=intro, imageinfo=imageinfo)
    alias = gateway.cache.get(alias_key)
    if alias is not None and isinstance(alias.body, dict):
        target_key = alias.body.get("target_key")
        if isinstance(target_key, str):
            target = gateway.cache.get(target_key)
            if target is not None:
                return target, title, alias_key
    return None, None, None


def _extract_single_record(body: dict, requested_as: str | None = None) -> dict | None:
    found, _ = wiki.extract_pages(body)
    if not found:
        return None
    record = dict(found[0])
    if requested_as is not None and requested_as != record["title"]:
        record["requested_as"] = requested_as
    return record


def page(
    gateway: Gateway,
    titles: Sequence[str],
    *,
    wikitext: bool = False,
    intro: bool = False,
    sections: bool = False,
    section: int | None = None,
    imageinfo: bool = False,
    refresh: bool = False,
) -> Envelope:
    cleaned = _unique(titles)
    _require(cleaned, "a page lookup needs at least one title")
    tally = Tally()

    if sections or section is not None:
        _require(
            len(cleaned) == 1,
            "--sections and --section take one title at a time",
        )
        title = cleaned[0]
        if sections:
            return _sections(gateway, title, tally, refresh)
        _require(section >= 0, "--section must be 0 or greater")
        return _section(gateway, title, section, tally, refresh)

    now = gateway._clock()
    cached_entries: dict[str, tuple[CacheEntry, str | None, str | None]] = {}
    records_by_requested: dict[str, dict] = {}
    to_fetch: list[str] = []

    for title in cleaned:
        entry, alias_from, alias_key = _lookup_cached_page(
            gateway, title, wikitext=wikitext, intro=intro, imageinfo=imageinfo
        )
        if entry is not None:
            cached_entries[title] = (entry, alias_from, alias_key)
        if not refresh and entry is not None and entry.stale_after > now:
            record = _extract_single_record(entry.body, alias_from)
            if record is not None:
                tally.add(gateway.read_fresh(entry))
                records_by_requested[title] = record
                continue
        to_fetch.append(title)

    extra_records: list[dict] = []
    for chunk in _chunks(to_fetch, wiki.MAX_TITLES_PER_QUERY):
        conditional_entry = None
        conditional_alias_key = None
        if len(chunk) == 1 and chunk[0] in cached_entries:
            conditional_entry, _, conditional_alias_key = cached_entries[chunk[0]]
        params = wiki.page_params(chunk, wikitext=wikitext, intro=intro, imageinfo=imageinfo)
        sent_before = gateway.client.requests_sent
        try:
            raw = gateway.fetch_upstream(
                WIKI_API,
                params=params,
                mediawiki=True,
                validate=wiki.check_media_response,
                conditional_entry=conditional_entry,
            )
        except GatewayError:
            if not all(title in cached_entries for title in chunk):
                raise
            failed_requests = gateway.client.requests_sent - sent_before
            for index, title in enumerate(chunk):
                entry, alias_from, _ = cached_entries[title]
                stale_result = gateway.serve_stale(
                    entry,
                    upstream_requests=failed_requests if index == 0 else 0,
                    count_stale=index == 0,
                )
                tally.add(stale_result)
                record = _extract_single_record(stale_result.data, alias_from)
                if record is not None:
                    records_by_requested[title] = record
            continue

        if raw.not_modified:
            if conditional_alias_key is not None:
                gateway.cache.touch(conditional_alias_key, raw.fetched_at)
            tally.add(FetchResult(raw.data, raw.meta))
            single_title = chunk[0]
            _, alias_from, _ = cached_entries[single_title]
            record = _extract_single_record(raw.data, alias_from)
            if record is not None:
                records_by_requested[single_title] = record
            continue

        tally.add(FetchResult(raw.data, raw.meta))
        resolved = wiki.resolve_requested_titles(raw.data, chunk)
        unpacked = wiki.split_page_response(raw.data)
        by_canonical: dict[str, dict] = {}
        canonical_keys: dict[str, str] = {}
        for canonical_title, single_body in unpacked:
            canonical_key = _page_cache_key(
                canonical_title, wikitext=wikitext, intro=intro, imageinfo=imageinfo
            )
            single_params = wiki.page_params(
                [canonical_title], wikitext=wikitext, intro=intro, imageinfo=imageinfo
            )
            keep_validators = len(chunk) == 1 and canonical_title == chunk[0]
            gateway.cache.put(
                canonical_key,
                gateway.url_for(WIKI_API, single_params),
                single_body,
                fetched_at=raw.fetched_at,
                ttl_seconds=TTL_SECONDS["page"],
                content_type="application/json",
                etag=raw.etag if keep_validators else None,
                last_modified=raw.last_modified if keep_validators else None,
            )
            canonical_keys[canonical_title] = canonical_key
            extracted = _extract_single_record(single_body)
            if extracted is not None:
                by_canonical[canonical_title] = extracted

        matched_canonicals: set[str] = set()
        for req_title in chunk:
            target_title = resolved.get(req_title, req_title)
            if target_title in by_canonical:
                matched_canonicals.add(target_title)
                record = dict(by_canonical[target_title])
                if req_title != target_title:
                    record["requested_as"] = req_title
                    alias_params = wiki.page_params(
                        [req_title], wikitext=wikitext, intro=intro, imageinfo=imageinfo
                    )
                    gateway.cache.put(
                        _page_alias_key(
                            req_title, wikitext=wikitext, intro=intro, imageinfo=imageinfo
                        ),
                        gateway.url_for(WIKI_API, alias_params),
                        {
                            "target_key": canonical_keys[target_title],
                            "from": req_title,
                            "to": target_title,
                        },
                        fetched_at=raw.fetched_at,
                        ttl_seconds=TTL_SECONDS["page"],
                        content_type="application/json",
                    )
                records_by_requested[req_title] = record

        for canonical_title, record in by_canonical.items():
            if canonical_title not in matched_canonicals:
                extra_records.append(record)

    records: list[dict] = []
    emitted_canonicals: set[str] = set()
    for title in cleaned:
        record = records_by_requested.get(title)
        if record is not None and record["title"] not in emitted_canonicals:
            emitted_canonicals.add(record["title"])
            records.append(record)
    for record in extra_records:
        if record["title"] not in emitted_canonicals:
            emitted_canonicals.add(record["title"])
            records.append(record)
    return Envelope.success({"pages": records}, tally.meta())


def _sections(gateway: Gateway, title: str, tally: Tally, refresh: bool) -> Envelope:
    result = gateway.fetch(
        cache_key("page:sections", title),
        WIKI_API,
        ttl_seconds=TTL_SECONDS["page"],
        params=wiki.sections_params(title),
        mediawiki=True,
        refresh=refresh,
        validate=wiki.check_media_response,
    )
    tally.add(result)
    parsed = result.data.get("parse", {})
    sections = [
        {
            "index": item.get("index"),
            "line": item.get("line"),
            "level": item.get("level"),
            "from_title": item.get("fromtitle"),
        }
        for item in parsed.get("sections", [])
    ]
    data = {
        "page": parsed.get("title", title),
        "pageid": parsed.get("pageid"),
        "sections": sections,
    }
    return Envelope.success(data, tally.meta())


def _section(gateway: Gateway, title: str, section: int, tally: Tally, refresh: bool) -> Envelope:
    result = gateway.fetch(
        cache_key("page:section", title, section),
        WIKI_API,
        ttl_seconds=TTL_SECONDS["page"],
        params=wiki.section_params(title, section),
        mediawiki=True,
        refresh=refresh,
        validate=wiki.check_media_response,
    )
    tally.add(result)
    parsed = result.data.get("parse", {})
    data = {
        "page": parsed.get("title", title),
        "section": section,
        "wikitext": parsed.get("wikitext"),
    }
    return Envelope.success(data, tally.meta())


# -- structured tables ------------------------------------------------------------


def bucket(
    gateway: Gateway,
    *,
    query: str | None = None,
    table: str | None = None,
    select: Sequence[str] = (),
    where: Sequence[str] = (),
    category: str | None = None,
    join: Sequence[str] = (),
    order_by: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    list_tables: bool = False,
    describe: str | None = None,
    refresh: bool = False,
) -> Envelope:
    if list_tables:
        return _tables(gateway, refresh)
    if describe is not None:
        return _schema(gateway, describe, refresh)
    _require(
        not (query is not None and table is not None),
        "pass a raw query with --query, or structured flags, not both",
    )
    lua = (
        query.strip()
        if query is not None
        else _structured_query(table, select, where, category, join, order_by, limit, offset)
    )
    _require(lua.endswith(".run()"), "a Bucket query must end with .run()")

    sent_before = gateway.client.requests_sent
    try:
        result = gateway.fetch(
            cache_key("bucket", lua),
            WIKI_API,
            ttl_seconds=TTL_SECONDS["bucket"],
            params={"action": "bucket", "format": "json", "query": lua},
            mediawiki=True,
            refresh=refresh,
            validate=_reject_bucket_error,
        )
    except (BucketUnavailableError, UpstreamError) as first_failure:
        # A rate limit or a spent budget is not a fallback trigger: it must stop the caller.
        page_title = bucket_source.page_name_in_query(lua)
        if page_title is None:
            raise BucketUnavailableError(
                f"the structured table API could not answer: {first_failure.message}",
                recovery="Retry later, or use the page command for the raw wiki page. "
                "The structured table API is best effort.",
            ) from first_failure
        failed_requests = gateway.client.requests_sent - sent_before
        return _degraded(gateway, lua, page_title, refresh, first_failure, failed_requests)

    tally = Tally()
    tally.add(result)
    return Envelope.success({"query": lua, "rows": bucket_source.rows(result.data)}, tally.meta())


def _structured_query(
    table: str | None,
    select: Sequence[str],
    where: Sequence[str],
    category: str | None,
    join: Sequence[str],
    order_by: str | None,
    limit: int | None,
    offset: int | None,
) -> str:
    _require(table is not None, "a structured query needs --from with a table name")
    return bucket_source.build_query(
        table=table,
        select=tuple(field for entry in select for field in entry.split(",") if field.strip()),
        wheres=tuple(where),
        category=category,
        joins=tuple(join),
        order_by=order_by,
        limit=limit,
        offset=offset,
    )


def _reject_bucket_error(data: object) -> None:
    if bucket_source.is_error(data):
        raise BucketUnavailableError(bucket_source.error_message(data))


def _degraded(
    gateway: Gateway,
    lua: str,
    page_title: str,
    refresh: bool,
    failure: GatewayError,
    failed_requests: int,
) -> Envelope:
    """Answer from the raw page when the structured source failed for a single-page lookup.

    ``failed_requests`` is what the failed attempt cost, so the answer reports everything it
    spent on the upstream.
    """
    try:
        envelope = page(gateway, [page_title], wikitext=True, refresh=refresh)
    except GatewayError as fallback_failure:
        raise BucketUnavailableError(
            f"the structured table API could not answer ({failure.message}), and the "
            f"wiki page could not be fetched either ({fallback_failure.message})",
            recovery="Retry later. The structured table API is best effort.",
        ) from fallback_failure
    data = {
        "query": lua,
        "rows": [],
        "fallback": "page",
        "reason": failure.message,
        "page": envelope.data["pages"][0] if envelope.data["pages"] else None,
    }
    meta = envelope.meta
    meta.degraded = True
    meta.upstream_requests += failed_requests
    return Envelope.success(data, meta)


def _tables(gateway: Gateway, refresh: bool) -> Envelope:
    result = gateway.fetch(
        "bucket:tables",
        WIKI_API,
        ttl_seconds=TTL_SECONDS["bucket_tables"],
        params=wiki.table_list_params(),
        mediawiki=True,
        refresh=refresh,
        validate=wiki.check_media_response,
    )
    listed = result.data.get("query", {}).get("allpages", [])
    tables = [
        {"name": wiki.title_to_table(entry["title"]), "title": entry["title"]}
        for entry in listed
        if isinstance(entry, dict) and "title" in entry
    ]
    tally = Tally()
    tally.add(result)
    return Envelope.success({"tables": tables}, tally.meta())


def _schema(gateway: Gateway, table: str, refresh: bool) -> Envelope:
    name = table.strip().lower()
    _require(bool(bucket_source.IDENTIFIER.match(name)), f"not a table name: {table!r}")
    title = wiki.table_to_title(name)
    result = gateway.fetch(
        cache_key("bucket:schema", name),
        WIKI_API,
        ttl_seconds=TTL_SECONDS["bucket_schema"],
        params=wiki.schema_params(title),
        mediawiki=True,
        refresh=refresh,
        validate=wiki.check_media_response,
    )
    pages = result.data.get("query", {}).get("pages", [])
    page_record = pages[0] if pages and isinstance(pages[0], dict) else {}
    revisions = page_record.get("revisions") or []
    content = (
        revisions[0].get("slots", {}).get("main", {}).get("content")
        if revisions and isinstance(revisions[0], dict)
        else None
    )
    _require(
        content is not None and not page_record.get("missing"),
        f"no table named {name!r}: run bucket --list for the table names",
    )
    try:
        fields = json.loads(content)
    except ValueError:
        fields = None
    data = {"table": name, "title": title}
    if isinstance(fields, dict):
        data["fields"] = fields
    else:
        data["schema_text"] = content
    tally = Tally()
    tally.add(result)
    return Envelope.success(data, tally.meta())


# -- cache -------------------------------------------------------------------------


def cache_stats(gateway: Gateway) -> Envelope:
    stats = gateway.cache.stats()
    budget = gateway.gate.status()
    data = {
        "cache": {
            "path": str(gateway.cache.path),
            "entries": stats.content_entries,
            "fresh": stats.fresh_entries,
            "expired": stats.expired_entries,
            "hits": stats.hits,
            "misses": stats.misses,
            "stale_served": stats.stale_served,
            "hit_rate": stats.hit_rate,
            "oldest_fetched_at": stats.oldest_fetched_at,
            "newest_fetched_at": stats.newest_fetched_at,
            "size_bytes": stats.db_size_bytes,
        },
        "budget": {
            "used": budget.used,
            "limit": budget.limit,
            "remaining": budget.remaining,
            "window_seconds": budget.window_seconds,
            "window_reset_at": budget.window_reset_at,
            "upstream_requests_total": budget.upstream_requests_total,
        },
    }
    return Envelope.success(data, Meta(cached=True))


def cache_inspect(gateway: Gateway, key: str, *, title: str | None = None) -> Envelope:
    entry = gateway.cache.get(key)
    if entry is None:
        raise UsageError(f"no cache entry named {key!r}")
    remaining = entry.seconds_remaining(now=gateway._clock())
    data: dict[str, object] = {
        "key": entry.key,
        "url": entry.url,
        "fetched_at": entry.fetched_at,
        "ttl_seconds": entry.ttl_seconds,
        "seconds_remaining": remaining,
        "fresh": remaining > 0,
        "etag": entry.etag,
        "last_modified": entry.last_modified,
    }
    if title is None:
        data["body"] = entry.body
        return Envelope.success(data, Meta(cached=True))
    data["page"] = _extract_cached_page(gateway, entry, title)
    return Envelope.success(data, Meta(cached=True))


def _extract_cached_page(gateway: Gateway, entry: CacheEntry, title: str) -> dict:
    needle = _fold_title(title)
    _require(needle, "cache inspect --title needs a page title")
    if not entry.key.startswith("page:") or not isinstance(entry.body, dict):
        raise UsageError(f"cache entry {entry.key!r} is not a cached page response")

    params = parse_qs(urlsplit(entry.url).query)
    if "parse" in entry.body and isinstance(entry.body["parse"], dict):
        parsed = entry.body["parse"]
        parsed_title = str(parsed.get("title") or "")
        requested_page = params.get("page", [""])[0]
        candidates = [name for name in (parsed_title, requested_page) if name]
        if not any(_fold_title(name) == needle for name in candidates):
            available = ", ".join(_unique(candidates)) or "(none)"
            raise UsageError(
                f"no page titled {title!r} in cache entry {entry.key!r}; "
                f"available titles: {available}"
            )
        if "sections" in parsed:
            sections = [
                {
                    "index": item.get("index"),
                    "line": item.get("line"),
                    "level": item.get("level"),
                    "from_title": item.get("fromtitle"),
                }
                for item in parsed.get("sections", [])
            ]
            return {
                "title": parsed_title or requested_page,
                "pageid": parsed.get("pageid"),
                "sections": sections,
            }
        raw_section = params.get("section", [None])[0]
        section_value: int | str | None = (
            int(raw_section)
            if isinstance(raw_section, str) and raw_section.isdigit()
            else raw_section
        )
        return {
            "title": parsed_title or requested_page,
            "section": section_value,
            "wikitext": parsed.get("wikitext"),
        }

    if "query" not in entry.body:
        raise UsageError(f"cache entry {entry.key!r} is not a cached page response")

    records, _ = wiki.extract_pages(entry.body)
    requested_titles = _unique(params.get("titles", [""])[0].split("|"))
    resolved = wiki.resolve_requested_titles(entry.body, requested_titles)
    stored_aliases = gateway.cache.page_aliases(entry.key)

    aliases_by_title: dict[str, list[str]] = {}
    for req_title, target_title in resolved.items():
        if req_title != target_title:
            aliases_by_title.setdefault(target_title, []).append(req_title)
    if len(records) == 1:
        only_title = records[0]["title"]
        for alias in stored_aliases:
            if alias != only_title:
                aliases_by_title.setdefault(only_title, []).append(alias)

    for record in records:
        if _fold_title(record["title"]) == needle:
            return record
    for record in records:
        requested_as = record.get("requested_as")
        if isinstance(requested_as, str) and _fold_title(requested_as) == needle:
            return record
        for alias in aliases_by_title.get(record["title"], ()):
            if _fold_title(alias) == needle:
                matched = dict(record)
                matched.setdefault("requested_as", alias)
                return matched

    available = ", ".join(record["title"] for record in records) or "(none)"
    raise UsageError(
        f"no page titled {title!r} in cache entry {entry.key!r}; available titles: {available}"
    )


def cache_find(gateway: Gateway, title: str, limit: int = DEFAULT_CACHE_FIND_LIMIT) -> Envelope:
    """Find cached page requests by title without spending an upstream request."""
    needle = _fold_title(title)
    _require(needle, "cache find needs a page title or title fragment")
    _require(
        1 <= limit <= MAX_CACHE_FIND_LIMIT,
        f"cache find limit must be between 1 and {MAX_CACHE_FIND_LIMIT}",
    )
    now = gateway._clock()
    matches = []
    for entry in gateway.cache.page_request_metadata():
        params = parse_qs(urlsplit(entry.url).query)
        requested_titles = _unique(params.get("titles", params.get("page", [""]))[0].split("|"))
        entry_titles = _unique(entry.titles) or requested_titles
        matched_titles = _unique(
            name
            for name in (*requested_titles, *entry.titles, *entry.aliases)
            if needle in _fold_title(name)
        )
        if not matched_titles:
            continue
        match = {
            "key": entry.key,
            "titles": entry_titles,
            "matched_titles": matched_titles,
            "mode": _page_request_mode(params),
            "fetched_at": iso_utc(entry.fetched_at),
            "fresh": entry.stale_after > now,
        }
        if "section" in params:
            match["section"] = params["section"][0]
        matches.append(match)
        if len(matches) == limit:
            break
    return Envelope.success({"entries": matches}, Meta(cached=True))


def _fold_title(title: str) -> str:
    return " ".join(title.replace("_", " ").split()).casefold()


def _page_request_mode(params: dict[str, list[str]]) -> str:
    if params.get("action") == ["parse"]:
        return "section" if "section" in params else "sections"
    base = "wikitext" if "rvslots" in params else ("intro" if "exintro" in params else "extract")
    return f"{base}+imageinfo" if "iiprop" in params else base


def cache_clear(gateway: Gateway, older_than: str | None = None) -> Envelope:
    seconds = parse_duration(older_than) if older_than else None
    removed = gateway.cache.clear(older_than_seconds=seconds, now=gateway._clock())
    return Envelope.success({"removed": removed}, Meta(cached=True))


def parse_duration(text: str) -> int:
    """``12h``, ``30m``, ``7d`` or ``90s`` to seconds."""
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    suffix = text[-1].lower() if text else ""
    number = text[:-1] if suffix in units else text
    if suffix and suffix not in units:
        raise UsageError(f"cannot read the duration {text!r}: use a number with s, m, h, d or w")
    if not number.isdigit():
        raise UsageError(f"cannot read the duration {text!r}: use a number with s, m, h, d or w")
    return int(number) * units[suffix or "s"]


__all__ = [
    "DEFAULT_CATEGORY_LIMIT",
    "DEFAULT_SEARCH_LIMIT",
    "Tally",
    "bucket",
    "cache_clear",
    "cache_find",
    "cache_inspect",
    "cache_stats",
    "category",
    "page",
    "parse_duration",
    "prices",
    "search",
]
