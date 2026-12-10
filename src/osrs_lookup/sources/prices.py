"""The real-time prices API: item mapping and price snapshots."""

from collections.abc import Sequence

from osrs_lookup.errors import UpstreamError

MAPPING = "mapping"
ENDPOINT_TTLS = {
    MAPPING: "prices_mapping",
    "latest": "prices_latest",
    "5m": "prices_5m",
    "1h": "prices_1h",
}
ENDPOINTS = tuple(ENDPOINT_TTLS)


SUGGESTION_LIMIT = 5


def suggest(
    mapping: list[dict], names: Sequence[str], limit: int = SUGGESTION_LIMIT
) -> dict[str, list[str]]:
    """Candidate names for unresolved lookups, taken from the mapping already in hand.

    Prefix matches come before substring matches, so ``Obligator`` finds
    ``Obligator (uncharged)`` first. This never touches the upstream.
    """
    candidates = sorted({str(record["name"]) for record in mapping}, key=str.casefold)
    suggestions: dict[str, list[str]] = {}
    for name in names:
        folded = name.strip().casefold()
        if not folded:
            continue
        prefix = [c for c in candidates if c.casefold().startswith(folded)]
        inside = [c for c in candidates if folded in c.casefold() and c not in prefix]
        matches = (prefix + inside)[:limit]
        if matches:
            suggestions[name] = matches
    return suggestions


def check_mapping(data: object) -> None:
    if not isinstance(data, list):
        raise UpstreamError("the prices API returned a mapping that is not a list")
    for record in data:
        if not isinstance(record, dict) or "id" not in record or "name" not in record:
            raise UpstreamError("the prices API returned a mapping record without an id or a name")


def check_snapshot(data: object) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise UpstreamError("the prices API returned a snapshot without a data object")


def resolve(mapping: list[dict], names: list[str]) -> tuple[list[int], list[str]]:
    """Map item names to ids. Names match exactly, ignoring case and surrounding spaces."""
    wanted = {name.strip().casefold(): None for name in names}
    unresolved = [name for name in names if not name.strip()]
    for record in mapping:
        folded = str(record["name"]).casefold()
        if folded in wanted and wanted[folded] is None:
            wanted[folded] = int(record["id"])
    ids: list[int] = []
    for name in names:
        if not name.strip():
            continue
        found = wanted[name.strip().casefold()]
        if found is None:
            unresolved.append(name)
        elif found not in ids:
            ids.append(found)
    return ids, unresolved


__all__ = [
    "ENDPOINTS",
    "ENDPOINT_TTLS",
    "MAPPING",
    "SUGGESTION_LIMIT",
    "check_mapping",
    "check_snapshot",
    "resolve",
    "suggest",
]
