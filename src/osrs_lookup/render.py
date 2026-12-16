"""Readable text for people. The JSON envelope is the contract; this is a convenience."""

from datetime import datetime

from osrs_lookup.models import Envelope

CELL_LIMIT = 60


def _short(value: object, limit: int = CELL_LIMIT) -> str:
    if value is None:
        return "-"
    if isinstance(value, dict):
        return "{...}"
    if isinstance(value, (list, tuple)):
        return ", ".join(_short(item, limit) for item in value[:4])
    text = str(value).replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "..."


def _table(headers: list[str], rows: list[list[object]]) -> str:
    table = [[_short(value) for value in row] for row in rows]
    widths = [
        min(CELL_LIMIT, max(len(header), *(len(row[i]) for row in table)))
        for i, header in enumerate(headers)
    ]
    lines = ["  ".join(header.ljust(width) for header, width in zip(headers, widths, strict=True))]
    for row in table:
        lines.append(
            "  ".join(cell[:width].ljust(width) for cell, width in zip(row, widths, strict=True))
        )
    return "\n".join(lines)


def prices(data: dict, meta: object) -> str:
    items = data["items"]
    if not items:
        text = f"No items for endpoint {data['endpoint']}."
    elif data["endpoint"] == "mapping":
        headers = ["id", "name", "members", "value"]
        rows = [[item.get(h) for h in headers] for item in items]
        text = _table(headers, rows)
    else:
        quote_fields = sorted({key for item in items for key in item} - {"id", "name", "members"})
        headers = ["id", "name", *quote_fields]
        rows = [[item.get(h) for h in headers] for item in items]
        text = _table(headers, rows)
    if data.get("unresolved_names"):
        text += "\nNot found in the item mapping: " + ", ".join(data["unresolved_names"])
        for name, matches in (data.get("name_suggestions") or {}).items():
            text += "\n  closest names for " + name + ": " + ", ".join(matches)
    return text


def search(data: dict, meta: object) -> str:
    lines = [f"{data['total_hits']} pages match {data['query']!r}"]
    for hit in data["results"]:
        lines.append(f"  {hit['title']}  (page {hit['pageid']})")
        if hit.get("snippet"):
            lines.append(f"      {hit['snippet'][:200]}")
    return "\n".join(lines)


def category(data: dict, meta: object) -> str:
    lines = [f"{len(data['members'])} pages in {data['category']}"]
    lines += [f"  {member['title']}" for member in data["members"]]
    if data.get("more_pages"):
        lines.append("  (more pages exist; raise --limit)")
    return "\n".join(lines)


def page(data: dict, meta: object) -> str:
    if "sections" in data:
        lines = [f"Sections of {data['page']}:"]
        for section in data["sections"]:
            lines.append(f"  {section['index'] or '-'}  {section['line']}")
        return "\n".join(lines)
    if "wikitext" in data and "pages" not in data:
        return f"Section {data['section']} of {data['page']}:\n\n{data['wikitext'] or '(empty)'}"
    return "\n\n".join(_page_block(record) for record in data["pages"])


def _page_block(record: dict) -> str:
    head = record["title"]
    if record.get("requested_as"):
        head += f"  (requested as {record['requested_as']})"
    if record.get("missing"):
        return f"{head}\n  (no such page)"
    lines = [head]
    if record.get("revid"):
        lines.append(f"  revision {record['revid']}, {record.get('timestamp')}")
    for image in record.get("imageinfo") or ():
        lines.append(
            f"  image: {image.get('url')} "
            f"({image.get('width')}x{image.get('height')}, {image.get('mime')})"
        )
    body = record.get("extract") if "extract" in record else record.get("wikitext")
    if body and str(body).strip():
        return "\n".join(lines) + "\n\n" + body
    if record.get("hint"):
        return "\n".join(lines) + "\n\n(" + record["hint"] + ")"
    return "\n".join(lines) + "\n\n(no text)"


def bucket(data: dict, meta: object) -> str:
    if "tables" in data:
        names = "\n".join(f"  {table['name']}" for table in data["tables"])
        return f"{len(data['tables'])} tables:\n{names}"
    if "fields" in data or "schema_text" in data:
        return _schema(data)
    if data.get("fallback") == "page":
        return _degraded(data)
    rows = data["rows"]
    if not rows:
        return "No rows."
    headers = list(dict.fromkeys(key for row in rows for key in row))
    table = _table(headers, [[row.get(h) for h in headers] for row in rows])
    return f"{len(rows)} rows:\n{table}"


def _schema(data: dict) -> str:
    head = f"Table {data['table']} ({data['title']})"
    fields = data.get("fields") or {}
    if not fields:
        return head + "\n" + (data.get("schema_text") or "(no schema)")
    lines = [head]
    for name, spec in fields.items():
        repeated = " (repeated)" if isinstance(spec, dict) and spec.get("repeated") else ""
        kind = spec.get("type", "?") if isinstance(spec, dict) else "?"
        lines.append(f"  {name}: {kind}{repeated}")
    return "\n".join(lines)


def _degraded(data: dict) -> str:
    record = data.get("page") or {}
    body = record.get("wikitext") or record.get("extract") or "(no text)"
    return (
        f"The structured table API could not answer ({data['reason']}).\n"
        f"Falling back to the wiki page {record.get('title', '')}:\n\n{body}"
    )


def next_budget_slot(reset_at: datetime) -> str:
    return f"Next request slot may open at: {reset_at}"


def cache_stats(data: dict, meta: object) -> str:
    cache, budget = data["cache"], data["budget"]
    hit_rate = f", hit rate {cache['hit_rate']:.0%}" if cache["hit_rate"] is not None else ""
    oldest_expires = budget["window_reset_at"]
    expiry = (
        f"Oldest counted request ages out at: {oldest_expires}"
        if oldest_expires
        else "No counted requests in this window"
    )
    return "\n".join(
        [
            f"Cache: {cache['entries']} entries "
            f"({cache['fresh']} fresh, {cache['expired']} expired), "
            f"{cache['size_bytes'] // 1024} KiB",
            f"  {cache['path']}",
            f"Lookups: {cache['hits']} hits, {cache['misses']} misses{hit_rate}, "
            f"{cache['stale_served']} served stale",
            f"Budget: {budget['used']} of {budget['limit']} upstream requests used "
            f"({budget['remaining']} remaining) in a "
            f"{budget['window_seconds'] / 60:.0f} minute window",
            f"  {expiry}",
            f"Upstream requests since install: {budget['upstream_requests_total']}",
        ]
    )


def cache_find(data: dict, meta: object) -> str:
    entries = data["entries"]
    if not entries:
        return "No matching cached page responses."
    rows = [
        [
            entry["key"],
            f"section {entry['section']}" if "section" in entry else entry["mode"],
            "fresh" if entry["fresh"] else "expired",
            entry["fetched_at"].isoformat(),
            ", ".join(entry["titles"]),
        ]
        for entry in entries
    ]
    return _table(["Key", "Mode", "Status", "Fetched", "Titles"], rows)


def cache_inspect(data: dict, meta: object) -> str:
    remaining = max(0, int(data["seconds_remaining"]))
    if "page" in data:
        status = f"fresh for another {remaining}s" if data["fresh"] else "expired"
        header = f"key: {data['key']} ({status})"
        record = data["page"]
        if "sections" in record:
            rendered = page({"page": record["title"], "sections": record["sections"]}, meta)
        elif "section" in record:
            rendered = page(
                {
                    "page": record["title"],
                    "section": record["section"],
                    "wikitext": record.get("wikitext"),
                },
                meta,
            )
        else:
            rendered = _page_block(record)
        return f"{header}\n\n{rendered}"
    return "\n".join(
        [
            f"key: {data['key']}",
            f"url: {data['url']}",
            f"fetched: {data['fetched_at']} (fresh for another {remaining}s)",
            f"validators: etag={data['etag'] or '-'}, last-modified={data['last_modified'] or '-'}",
            "",
            str(data["body"])[:4000],
        ]
    )


def cache_clear(data: dict, meta: object) -> str:
    return f"Removed {data['removed']} cached entries. Limiter and budget state are untouched."


def envelope_notes(envelope: Envelope) -> list[str]:
    meta = envelope.meta
    notes = []
    if meta.stale:
        notes.append(
            "STALE: the upstream could not be reached, so an expired cached answer was returned."
        )
    if meta.degraded:
        notes.append(
            "DEGRADED: the structured table API failed, so the answer comes from the raw page."
        )
    if envelope.ok:
        source = "cached" if meta.cached else "fetched"
        notes.append(f"{source}, {meta.upstream_requests} upstream request(s)")
    return notes
