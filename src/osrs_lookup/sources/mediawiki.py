"""The MediaWiki Action API: pages, sections, search, categories and the Bucket table pages."""

import html
import re
from collections.abc import Sequence

from osrs_lookup.errors import UpstreamError

# A non-bot client may send 50 titles per query; 20 also stays inside the extracts limit.
MAX_TITLES_PER_QUERY = 20
MAX_LIMIT = 500

# The wiki lists every Bucket table as a page in this namespace.
BUCKET_NAMESPACE = 9592
BUCKET_NAMESPACE_NAME = "Bucket"

BASE = {"action": "query", "format": "json", "formatversion": "2"}


def media_params(**extra: str | int) -> dict[str, str | int]:
    return {**BASE, **extra}


def parse_params(page: str, **extra: str | int) -> dict[str, str | int]:
    return {
        "action": "parse",
        "format": "json",
        "formatversion": "2",
        "page": page,
        **extra,
    }


def check_media_response(data: object) -> None:
    """The API reports many failures as HTTP 200 with an error object."""
    if isinstance(data, dict) and "error" in data:
        error = data["error"]
        if isinstance(error, dict):
            code, info = error.get("code", "unknown"), error.get("info", "")
            raise UpstreamError(f"the wiki API returned an error ({code}): {info}")
        raise UpstreamError(f"the wiki API returned an error: {error}")


def page_params(
    titles: list[str], *, wikitext: bool, intro: bool, imageinfo: bool
) -> dict[str, str | int]:
    props = ["revisions"]
    rvprop = "ids|timestamp"
    params: dict[str, str | int] = {"rvprop": rvprop}
    if wikitext:
        params.update({"rvprop": f"{rvprop}|content", "rvslots": "main"})
    else:
        props.append("extracts")
        params.update({"explaintext": 1})
        if intro:
            params["exintro"] = 1
    if imageinfo:
        props.append("imageinfo")
        params["iiprop"] = "url|size|mime|sha1"
    params.update({"titles": "|".join(titles), "prop": "|".join(props), "redirects": 1})
    return media_params(**params)


def sections_params(page: str) -> dict[str, str | int]:
    return parse_params(page, prop="sections")


def section_params(page: str, section: int) -> dict[str, str | int]:
    return parse_params(page, section=section, prop="wikitext")


def search_params(query: str, limit: int) -> dict[str, str | int]:
    return media_params(list="search", srsearch=query, srlimit=min(limit, MAX_LIMIT))


def category_params(category: str, limit: int) -> dict[str, str | int]:
    title = category if ":" in category else f"Category:{category}"
    return media_params(list="categorymembers", cmtitle=title, cmlimit=min(limit, MAX_LIMIT))


def table_list_params() -> dict[str, str | int]:
    return media_params(list="allpages", apnamespace=BUCKET_NAMESPACE, aplimit="max")


def schema_params(title: str) -> dict[str, str | int]:
    return media_params(titles=title, prop="revisions", rvprop="content", rvslots="main")


def table_to_title(table: str) -> str:
    """``infobox_item`` becomes ``Bucket:Infobox item``. Only the first word is capitalised."""
    return f"{BUCKET_NAMESPACE_NAME}:{' '.join(table.split('_')).capitalize()}"


def title_to_table(title: str) -> str:
    """``Bucket:Infobox item`` becomes ``infobox_item``."""
    name = title.split(":", 1)[1] if ":" in title else title
    return name.strip().replace(" ", "_").lower()


_SEARCH_TAG = re.compile(r"<[^>]+>")


def clean_search_results(data: dict) -> tuple[list[dict], int]:
    search = data.get("query", {}).get("search", [])
    if not isinstance(search, list):
        raise UpstreamError("the wiki API returned a search result that is not a list")
    results = []
    for hit in search:
        if not isinstance(hit, dict) or "title" not in hit:
            raise UpstreamError("the wiki API returned a search result without a title")
        results.append(
            {
                "title": hit["title"],
                "pageid": hit.get("pageid"),
                "snippet": html.unescape(_SEARCH_TAG.sub("", str(hit.get("snippet", "")))),
                "timestamp": hit.get("timestamp"),
            }
        )
    total = data.get("query", {}).get("searchinfo", {}).get("totalhits")
    return results, int(total) if isinstance(total, int) else len(results)


def _first_requested_title(title: str, aliases: dict) -> str:
    """Follow the normalization and redirect chain back to the title the caller asked for."""
    seen: set[str] = set()
    current = title
    while current in aliases and current not in seen:
        seen.add(current)
        previous = aliases[current]
        if not previous:
            break
        current = previous
    return current


def resolve_requested_titles(data: dict, requested: Sequence[str]) -> dict[str, str]:
    """Map each requested title forward through normalization and redirects to its target title."""
    query = data.get("query", {})
    forward: dict[str, str] = {}
    for entry in query.get("normalized", []) or []:
        if isinstance(entry, dict) and entry.get("from") and entry.get("to"):
            forward[str(entry["from"])] = str(entry["to"])
    for entry in query.get("redirects", []) or []:
        if isinstance(entry, dict) and entry.get("from") and entry.get("to"):
            forward[str(entry["from"])] = str(entry["to"])
    resolved: dict[str, str] = {}
    for title in requested:
        current = title
        seen: set[str] = set()
        while current in forward and current not in seen:
            seen.add(current)
            current = forward[current]
        resolved[title] = current
    return resolved


def split_page_response(data: dict) -> list[tuple[str, dict]]:
    """Unpack one page query response into one clean single-page response per returned page."""
    query = data.get("query", {})
    pages = query.get("pages", [])
    if not isinstance(pages, list):
        raise UpstreamError("the wiki API returned pages that are not a list")
    unpacked: list[tuple[str, dict]] = []
    for page in pages:
        if not isinstance(page, dict) or "title" not in page:
            raise UpstreamError("the wiki API returned a page without a title")
        unpacked.append((page["title"], {"batchcomplete": True, "query": {"pages": [page]}}))
    return unpacked


def extract_pages(data: dict) -> tuple[list[dict], list[dict]]:
    """Flatten one page query into plain records: content pulled out of its wrapper objects."""
    query = data.get("query", {})
    pages = query.get("pages", [])
    if not isinstance(pages, list):
        raise UpstreamError("the wiki API returned pages that are not a list")
    aliases = {r.get("to"): r.get("from") for r in query.get("normalized", []) or []}
    aliases.update({r.get("to"): r.get("from") for r in query.get("redirects", []) or []})
    records = []
    for page in pages:
        if not isinstance(page, dict) or "title" not in page:
            raise UpstreamError("the wiki API returned a page without a title")
        revisions = page.get("revisions") or []
        first = revisions[0] if revisions and isinstance(revisions[0], dict) else {}
        content = first.get("slots", {}).get("main", {}).get("content")
        if content is None:
            content = first.get("content")
        record: dict = {
            "title": page["title"],
            "pageid": page.get("pageid"),
            "missing": bool(page.get("missing")),
        }
        if "extract" in page:
            record["extract"] = page["extract"]
            if not record["missing"] and not str(page["extract"] or "").strip():
                record["hint"] = (
                    "the plain-text extract is empty: template-wrapped pages "
                    "need --wikitext or --sections"
                )
        if content is not None:
            record["wikitext"] = content
        if first.get("revid") is not None:
            record["revid"] = first["revid"]
            record["timestamp"] = first.get("timestamp")
        if "imageinfo" in page:
            record["imageinfo"] = page["imageinfo"]
        requested = _first_requested_title(record["title"], aliases)
        if requested != record["title"]:
            record["requested_as"] = requested
        records.append(record)
    return records, list(query.get("warnings", []) or [])


__all__ = [
    "BUCKET_NAMESPACE",
    "MAX_LIMIT",
    "MAX_TITLES_PER_QUERY",
    "category_params",
    "check_media_response",
    "clean_search_results",
    "extract_pages",
    "media_params",
    "page_params",
    "resolve_requested_titles",
    "schema_params",
    "search_params",
    "section_params",
    "sections_params",
    "split_page_response",
    "table_list_params",
    "table_to_title",
    "title_to_table",
]
