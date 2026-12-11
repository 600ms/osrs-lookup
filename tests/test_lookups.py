"""The lookup functions: what they request, what they return, and when they go back upstream."""

import httpx2
import pytest

from osrs_lookup import render
from osrs_lookup.errors import (
    EXIT_BUDGET_EXHAUSTED,
    EXIT_RATE_LIMITED,
    EXIT_UPSTREAM_ERROR,
    EXIT_USAGE,
    BucketUnavailableError,
    BudgetExhaustedError,
    RateLimitedError,
    UpstreamError,
    UsageError,
)
from osrs_lookup.lookups import (
    cache_clear,
    cache_find,
    cache_inspect,
    cache_stats,
    category,
    page,
    parse_duration,
    prices,
    search,
)
from osrs_lookup.models import Envelope, iso_utc
from osrs_lookup.sources import TTL_SECONDS, cache_key
from tests.conftest import Clock
from tests.shapes import (
    ABYSSAL_WHIP,
    LATEST,
    LOBSTER,
    MAPPING,
    Router,
    category_members,
    hit,
    mapping_record,
    media_error,
    pages,
    parsed,
    quote,
    search_result,
    snapshot,
    wiki_page,
)


def page_answer_from_request(request: httpx2.Request) -> httpx2.Response:
    """One page query answered for exactly the titles the request asked about."""
    titles = request.url.params["titles"].split("|")
    records = [
        {"pageid": index, "ns": 0, "title": title, "extract": f"{title} extract"}
        for index, title in enumerate(titles, 1)
    ]
    return httpx2.Response(200, json=pages(*records))


# -- cache hits -------------------------------------------------------------------


def test_the_same_page_lookup_twice_makes_one_upstream_request_then_none(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("extracts", pages(wiki_page("Lobster", extract="Lobster")))

    first = page(gateway, ["Lobster"])

    assert len(router.requests) == 1
    assert first.meta.cached is False and first.meta.upstream_requests == 1

    second = page(gateway, ["Lobster"])

    assert len(router.requests) == 1
    assert second.meta.cached is True
    assert second.meta.upstream_requests == 0
    assert second.data == first.data


def test_the_same_prices_lookup_twice_makes_one_upstream_request_then_none(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/latest", LATEST)

    first = prices(gateway, "latest", ids=[LOBSTER])

    assert len(router.requests) == 1
    assert first.meta.cached is False

    second = prices(gateway, "latest", ids=[LOBSTER])

    assert len(router.requests) == 1
    assert second.meta.cached is True
    assert second.meta.upstream_requests == 0


def test_the_same_search_twice_makes_one_upstream_request_then_none(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=search", search_result(hit("Lobster")))

    first = search(gateway, "lobster")

    assert len(router.requests) == 1
    assert first.meta.cached is False

    second = search(gateway, "lobster")

    assert len(router.requests) == 1
    assert second.meta.cached is True
    assert second.meta.upstream_requests == 0


# -- page batching ----------------------------------------------------------------


def test_forty_five_distinct_titles_cause_exactly_three_batched_requests(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on_raw("extracts", page_answer_from_request)
    titles = [f"Page {index}" for index in range(45)]

    result = page(gateway, titles)

    assert len(router.requests) == 3
    sent = [request.url.params["titles"].split("|") for request in router.requests]
    assert all(len(chunk) <= 20 for chunk in sent)
    flattened = [title for chunk in sent for title in chunk]
    assert sorted(flattened, key=lambda name: int(name.removeprefix("Page "))) == titles
    assert [record["title"] for record in result.data["pages"]] == titles


def test_duplicate_and_whitespace_padded_titles_are_requested_once(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on_raw("extracts", page_answer_from_request)

    result = page(gateway, ["Lobster", " Lobster ", "Lobster"])

    assert len(router.requests) == 1
    assert router.requests[0].url.params["titles"] == "Lobster"
    assert [record["title"] for record in result.data["pages"]] == ["Lobster"]


def test_a_single_title_causes_one_request(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on_raw("extracts", page_answer_from_request)

    page(gateway, ["Lobster"])

    assert len(router.requests) == 1


# -- page options and shapes --------------------------------------------------------


def test_the_default_page_read_requests_extracts_and_returns_it(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on(
        "extracts",
        pages({"pageid": 7, "ns": 0, "title": "Lobster", "extract": "Raw lobster"}),
    )

    result = page(gateway, ["Lobster"])

    assert router.requests[0].url.params["prop"] == "revisions|extracts"
    assert result.data["pages"] == [
        {
            "title": "Lobster",
            "pageid": 7,
            "missing": False,
            "extract": "Raw lobster",
        }
    ]


def test_a_page_read_with_wikitext_requests_revision_content_and_returns_it(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("rvprop=ids", pages(wiki_page("Lobster", wikitext="* raw lobster")))

    result = page(gateway, ["Lobster"], wikitext=True)

    url = router.requests[0].url
    assert url.params["rvprop"].endswith("|content") and url.params["rvslots"] == "main"
    assert result.data["pages"][0]["wikitext"] == "* raw lobster"


def test_an_intro_page_read_adds_exintro(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("extracts", pages(wiki_page("Lobster", extract="Raw")))

    page(gateway, ["Lobster"], intro=True)

    assert router.requests[0].url.params["exintro"] == "1"


def test_an_imageinfo_page_read_adds_the_imageinfo_property_and_returns_it(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on(
        "extracts",
        pages(wiki_page("Lobster", extract="Raw", imageinfo=[{"mime": "image/png"}])),
    )

    result = page(gateway, ["Lobster"], imageinfo=True)

    url = router.requests[0].url
    assert "imageinfo" in url.params["prop"] and url.params["iiprop"] == "url|size|mime|sha1"
    assert result.data["pages"][0]["imageinfo"] == [{"mime": "image/png"}]


def test_a_redirect_is_reported_through_requested_as(make_routed) -> None:
    gateway, router, _ = make_routed()
    body = pages(
        wiki_page("Abyssal whip", extract="A whip"),
        redirects=[{"from": "Whip", "to": "Abyssal whip"}],
    )
    router.on("extracts", body)

    result = page(gateway, ["Whip"])

    assert result.data["pages"][0]["requested_as"] == "Whip"
    assert result.data["pages"][0]["title"] == "Abyssal whip"


def test_a_normalize_and_redirect_chain_keeps_the_first_requested_title(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on(
        "extracts",
        pages(
            wiki_page("Abyssal whip (historical)", extract="A whip"),
            normalized=[{"from": "abyssal  whip", "to": "Abyssal whip"}],
            redirects=[{"from": "Abyssal whip", "to": "Abyssal whip (historical)"}],
        ),
    )

    result = page(gateway, ["abyssal  whip"])

    record = result.data["pages"][0]
    assert record["title"] == "Abyssal whip (historical)"
    assert record["requested_as"] == "abyssal  whip"


def test_a_missing_page_comes_back_with_missing_true(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("extracts", pages(wiki_page("Nothing", missing=True)))

    result = page(gateway, ["Nothing"])

    assert result.data["pages"][0]["missing"] is True


def test_an_empty_extract_carries_a_hint_at_wikitext_or_sections(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("extracts", pages(wiki_page("Update:Example", extract="")))

    result = page(gateway, ["Update:Example"])

    record = result.data["pages"][0]
    assert record["extract"] == ""
    assert "--wikitext" in record["hint"] and "--sections" in record["hint"]
    assert "--wikitext" in render.page(result.data, result.meta)


def test_a_missing_page_with_no_text_carries_no_hint(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("extracts", pages(wiki_page("Nothing", extract="", missing=True)))

    result = page(gateway, ["Nothing"])

    assert "hint" not in result.data["pages"][0]


def test_sections_returns_the_section_list(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on(
        "action=parse",
        parsed(
            "Lobster",
            sections=[
                {"index": "1", "line": "Combat", "level": 3, "fromtitle": "Lobster"},
                {"index": "2", "line": "Drops", "level": 2, "fromtitle": "Lobster"},
            ],
        ),
    )

    result = page(gateway, ["Lobster"], sections=True)

    assert result.data == {
        "page": "Lobster",
        "pageid": 7,
        "sections": [
            {"index": "1", "line": "Combat", "level": 3, "from_title": "Lobster"},
            {"index": "2", "line": "Drops", "level": 2, "from_title": "Lobster"},
        ],
    }
    assert router.requests[0].url.params["prop"] == "sections"


def test_section_returns_that_section_wikitext(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=parse", parsed("Lobster", wikitext="* raw lobster"))

    result = page(gateway, ["Lobster"], section=2)

    assert result.data == {"page": "Lobster", "section": 2, "wikitext": "* raw lobster"}
    assert router.requests[0].url.params["prop"] == "wikitext"


def test_sections_with_two_titles_raises_usage_error(make_routed) -> None:
    gateway, _, _ = make_routed()

    with pytest.raises(UsageError):
        page(gateway, ["Lobster", "Trout"], sections=True)


def test_a_negative_section_raises_usage_error(make_routed) -> None:
    gateway, _, _ = make_routed()

    with pytest.raises(UsageError):
        page(gateway, ["Lobster"], section=-1)


def test_an_empty_title_list_raises_usage_error(make_routed) -> None:
    gateway, _, _ = make_routed()

    with pytest.raises(UsageError):
        page(gateway, [])


# -- wiki API errors ---------------------------------------------------------------


def test_a_wiki_error_object_raises_upstream_error_and_is_not_cached(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=search", media_error())

    with pytest.raises(UpstreamError, match="the wiki API returned an error"):
        search(gateway, "lobster")

    with pytest.raises(UpstreamError):
        search(gateway, "lobster")

    assert len(router.requests) == 2


def test_a_category_error_object_raises_upstream_error_and_is_not_cached(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=categorymembers", media_error())

    with pytest.raises(UpstreamError):
        category(gateway, "Members items")

    with pytest.raises(UpstreamError):
        category(gateway, "Members items")

    assert len(router.requests) == 2


def test_a_page_error_object_raises_upstream_error_and_is_not_cached(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("extracts", media_error())

    with pytest.raises(UpstreamError):
        page(gateway, ["Lobster"])

    with pytest.raises(UpstreamError):
        page(gateway, ["Lobster"])

    assert len(router.requests) == 2


# -- prices ------------------------------------------------------------------------


def test_an_id_only_latest_lookup_makes_one_request_without_the_mapping(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/latest", LATEST)

    prices(gateway, "latest", ids=[LOBSTER])

    assert len(router.requests) == 1
    assert "/mapping" not in str(router.requests[0].url)


def test_an_id_only_lookup_never_re_fetches_an_expired_mapping(make_gateway) -> None:
    """The mapping's freshness is judged by the gateway's clock, never the wall clock."""
    router = Router()
    clock = Clock(start=10_000_000_000.0)
    gateway, _, _ = make_gateway(transport=httpx2.MockTransport(router), clock=clock)
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)

    named = prices(gateway, "latest", names=["Lobster"])
    assert named.data["items"][0]["name"] == "Lobster"
    assert len(router.requests) == 2

    clock.advance(48 * 3600)
    id_only = prices(gateway, "latest", ids=[LOBSTER])

    mapping_requests = [r for r in router.requests if str(r.url).endswith("/mapping")]
    assert len(mapping_requests) == 1, "an id-only lookup must not refetch the item mapping"
    assert id_only.meta.upstream_requests == 1
    assert id_only.data["items"][0]["name"] is None


def test_a_name_lookup_fetches_the_mapping_then_the_snapshot(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)

    result = prices(gateway, "latest", names=["Abyssal whip"])

    assert len(router.requests) == 2
    assert "/mapping" in str(router.requests[0].url)
    assert "/latest" in str(router.requests[1].url)
    assert result.data["items"] == [
        {
            "id": ABYSSAL_WHIP,
            "name": "Abyssal whip",
            "members": True,
            "highPrice": 1_500_000,
            "highPriceTime": 1_800_000_000,
            "lowPrice": 1_400_000,
            "lowPriceTime": 1_800_000_000,
            "highPriceVolume": 10,
            "lowPriceVolume": 10,
        }
    ]


def test_a_second_identical_name_lookup_adds_no_requests(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)

    prices(gateway, "latest", names=["Abyssal whip"])
    prices(gateway, "latest", names=["Abyssal whip"])

    assert len(router.requests) == 2
    assert len([request for request in router.requests if "/latest" in str(request.url)]) == 1


def test_names_resolve_case_insensitively(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)

    result = prices(gateway, "latest", names=["abyssal WHIP"])

    assert result.data["items"][0]["id"] == ABYSSAL_WHIP


def test_unresolved_price_names_come_with_suggestions_from_the_loaded_mapping(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", [mapping_record(5, "Obligator (uncharged)"), *MAPPING])
    router.on("/latest", LATEST)

    result = prices(gateway, "latest", names=["Obligator", "Lobst"])

    assert result.data["unresolved_names"] == ["Obligator", "Lobst"]
    assert result.data["name_suggestions"]["Obligator"] == ["Obligator (uncharged)"]
    assert result.data["name_suggestions"]["Lobst"] == ["Lobster"]
    assert "Obligator (uncharged)" in render.prices(result.data, result.meta)
    assert len(router.requests) == 2, "suggestions must cost no extra upstream request"


def test_name_suggestions_are_capped_at_five(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", [mapping_record(index, f"Shark {index} (charged)") for index in range(8)])
    router.on("/latest", snapshot({index: quote(1, 1) for index in range(8)}))

    result = prices(gateway, "latest", names=["shark"])

    assert len(result.data["name_suggestions"]["shark"]) == 5


def test_the_mapping_endpoint_suggests_names_for_its_own_misses(make_routed) -> None:
    """The mapping branch already holds the mapping, so a miss can suggest at zero cost."""
    gateway, router, _ = make_routed()
    router.on("/mapping", [mapping_record(5, "Obligator (uncharged)"), *MAPPING])

    result = prices(gateway, "mapping", names=["Lobst", "Lobster"])

    assert result.data["items"] == [mapping_record(LOBSTER, "Lobster")]
    assert result.data["unresolved_names"] == ["Lobst"]
    assert result.data["name_suggestions"]["Lobst"] == ["Lobster"]
    assert len(router.requests) == 1, "suggestions must cost no extra upstream request"


def test_unknown_names_are_reported_in_unresolved_names(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)

    result = prices(gateway, "latest", names=["Does not exist"])

    assert result.data["items"] == []
    assert result.data["unresolved_names"] == ["Does not exist"]


def test_the_mapping_endpoint_filters_by_id(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)

    result = prices(gateway, "mapping", ids=[LOBSTER])

    assert len(router.requests) == 1
    assert [record["id"] for record in result.data["items"]] == [LOBSTER]


def test_the_mapping_endpoint_filters_by_name_ignoring_case(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)

    result = prices(gateway, "mapping", names=["lobster"])

    assert [record["id"] for record in result.data["items"]] == [LOBSTER]


@pytest.mark.parametrize("endpoint", ["latest", "5m", "1h"])
def test_mapping_and_snapshot_union_the_id_and_name_filters(make_routed, endpoint) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)
    router.on(f"/{endpoint}", LATEST)
    filters = {"ids": [LOBSTER], "names": ["abyssal WHIP"]}

    for mode in ("mapping", endpoint):
        result = prices(gateway, mode, **filters)
        assert {record["id"] for record in result.data["items"]} == {LOBSTER, ABYSSAL_WHIP}


def test_mapping_keeps_matching_ids_when_a_name_is_unresolved(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)

    result = prices(gateway, "mapping", ids=[ABYSSAL_WHIP], names=["Lobst"])
    assert [record["id"] for record in result.data["items"]] == [ABYSSAL_WHIP]
    assert result.data["unresolved_names"] == ["Lobst"]
    assert result.data["name_suggestions"] == {"Lobst": ["Lobster"]}
    assert len(router.requests) == 1


def test_an_unknown_prices_endpoint_raises_usage_error(make_routed) -> None:
    gateway, _, _ = make_routed()

    with pytest.raises(UsageError, match="unknown prices endpoint"):
        prices(gateway, "weekly")


# -- TTL tiers ---------------------------------------------------------------------


def _tier_expiry(make_routed, *, register, lookup, ttl) -> None:
    gateway, router, clock = make_routed()
    register(router)

    lookup(gateway)
    first_requests = len(router.requests)

    clock.advance(ttl - 1)
    lookup(gateway)
    assert len(router.requests) == first_requests, "within the lifetime the cache serves"

    clock.advance(2)
    lookup(gateway)
    assert len(router.requests) > first_requests, "past the lifetime the upstream is asked again"


def test_prices_latest_stays_fresh_120_seconds(make_routed) -> None:
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("/latest", LATEST),
        lookup=lambda gateway: prices(gateway, "latest", ids=[LOBSTER]),
        ttl=120,
    )


def test_prices_5m_stays_fresh_300_seconds(make_routed) -> None:
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("/5m", LATEST),
        lookup=lambda gateway: prices(gateway, "5m", ids=[LOBSTER]),
        ttl=300,
    )


def test_prices_1h_stays_fresh_1800_seconds(make_routed) -> None:
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("/1h", LATEST),
        lookup=lambda gateway: prices(gateway, "1h", ids=[LOBSTER]),
        ttl=1800,
    )


def test_prices_mapping_stays_fresh_86400_seconds(make_routed) -> None:
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("/mapping", MAPPING),
        lookup=lambda gateway: prices(gateway, "mapping"),
        ttl=86_400,
    )


def test_page_stays_fresh_43200_seconds(make_routed) -> None:
    body = pages(wiki_page("Lobster", extract="Raw lobster"))
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("extracts", body),
        lookup=lambda gateway: page(gateway, ["Lobster"]),
        ttl=43_200,
    )


def test_search_stays_fresh_21600_seconds(make_routed) -> None:
    body = search_result(hit("Lobster"))
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("list=search", body),
        lookup=lambda gateway: search(gateway, "lobster"),
        ttl=21_600,
    )


def test_category_stays_fresh_21600_seconds(make_routed) -> None:
    body = category_members("Lobster")
    _tier_expiry(
        make_routed,
        register=lambda router: router.on("list=categorymembers", body),
        lookup=lambda gateway: category(gateway, "Items"),
        ttl=21_600,
    )


# -- search and category shapes -----------------------------------------------------


def test_search_strips_html_tags_from_snippets_and_reports_total_hits(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on(
        "list=search",
        search_result(hit("Lobster", snippet="A <i>raw</i> <b>lobster</b>"), total=1234),
    )

    result = search(gateway, "lobster")

    assert result.data["results"][0]["snippet"] == "A raw lobster"
    assert result.data["total_hits"] == 1234


def test_a_category_without_a_prefix_gets_the_category_prefix(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=categorymembers", category_members("Lobster"))

    category(gateway, "Members items")

    assert router.requests[0].url.params["cmtitle"] == "Category:Members items"


def test_category_more_pages_is_true_only_with_a_continuation(make_routed) -> None:
    gateway, router, _ = make_routed()
    # The real API puts the continuation at the top level (tests/shapes.py nests it, so build one).
    body = {
        "batchcomplete": True,
        "query": {"categorymembers": [{"pageid": 1, "ns": 0, "title": "Lobster"}]},
        "continue": {"cmcontinue": "next"},
    }
    router.on("list=categorymembers", body)

    result = category(gateway, "Members items")

    assert result.data["more_pages"] is True
    assert result.data["category"] == "Category:Members items"
    assert [member["title"] for member in result.data["members"]] == ["Lobster"]


def test_category_more_pages_is_false_without_a_continuation(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=categorymembers", category_members("Lobster"))

    result = category(gateway, "Members items")

    assert result.data["more_pages"] is False


def test_a_search_with_an_empty_query_raises_usage_error(make_routed) -> None:
    gateway, _, _ = make_routed()

    with pytest.raises(UsageError):
        search(gateway, "   ")


# -- cache commands ------------------------------------------------------------------


def test_cache_stats_reports_the_cache_and_budget_dictionaries_with_the_budget_used(
    make_routed,
) -> None:
    gateway, router, _ = make_routed()
    router.on_raw("extracts", page_answer_from_request)

    page(gateway, ["Lobster"])
    result = cache_stats(gateway)

    assert set(result.data) == {"cache", "budget"}
    assert set(result.data["cache"]) == {
        "path",
        "entries",
        "fresh",
        "expired",
        "hits",
        "misses",
        "stale_served",
        "hit_rate",
        "oldest_fetched_at",
        "newest_fetched_at",
        "size_bytes",
    }
    assert result.data["budget"]["used"] == gateway.gate.status().used == 1
    assert result.data["budget"]["used"] == len(router.requests)


def test_cache_find_locates_old_batched_responses_by_requested_or_resolved_title(
    make_routed,
) -> None:
    gateway, router, clock = make_routed(max_requests=1)
    router.on(
        "extracts",
        pages(
            wiki_page("Abyssal whip", extract="An old extract"),
            wiki_page("Raw lobster", extract="Another page"),
            redirects=[{"from": "Whip alias", "to": "Abyssal whip"}],
        ),
    )
    fetched_at = iso_utc(clock())
    page(gateway, ["Whip alias", "Raw lobster"], intro=True)
    with pytest.raises(BudgetExhaustedError):
        page(gateway, ["Abyssal whip"], intro=True)

    result = cache_find(gateway, "ABYSSAL_whip")
    entry = result.data["entries"][0]
    assert entry == {
        "key": cache_key("page", False, True, False, "Raw lobster", "Whip alias"),
        "titles": ["Abyssal whip"],
        "mode": "intro",
        "fetched_at": fetched_at,
        "fresh": True,
    }
    assert result.meta.cached and result.meta.upstream_requests == 0
    assert cache_find(gateway, "alias").data["entries"][0]["key"] == entry["key"]
    assert cache_find(gateway, "missing title").data["entries"] == []

    clock.advance(TTL_SECONDS["page"])
    assert cache_find(gateway, "abyssal whip").data["entries"][0]["fresh"] is False
    inspected = cache_inspect(gateway, entry["key"])
    assert inspected.data["fresh"] is False
    assert inspected.data["body"]["query"]["pages"][0]["extract"] == "An old extract"
    assert len(router.requests) == 1


def test_cache_find_limits_responses_newest_first_and_excludes_non_page_entries(
    make_routed,
) -> None:
    gateway, router, clock = make_routed()
    router.on("extracts", pages(wiki_page("Lobster")))
    router.on("action=parse", parsed("Lobster", wikitext="Food"))
    router.on("list=search", search_result(hit("Lobster")))
    page(gateway, ["Lobster"])
    clock.advance(2)
    page(gateway, ["Lobster"], section=2)
    search(gateway, "Lobster")
    sent = len(router.requests)

    limited = cache_find(gateway, "Lobster", limit=1).data["entries"]
    assert len(limited) == 1
    assert limited[0]["key"] == cache_key("page:section", "Lobster", 2)
    assert limited[0]["mode"] == "section"
    assert limited[0]["section"] == "2"
    assert [entry["mode"] for entry in cache_find(gateway, "Lobster").data["entries"]] == [
        "section",
        "extract",
    ]
    assert len(router.requests) == sent


def test_cache_inspect_for_an_unknown_key_raises_usage_error(make_routed) -> None:
    gateway, _, _ = make_routed()

    with pytest.raises(UsageError, match="no cache entry named 'prices:mapping'"):
        cache_inspect(gateway, "prices:mapping")


def test_cache_inspect_for_a_stored_entry_reports_the_full_request_url(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=search", search_result(hit("Lobster")))

    search(gateway, "lobster")
    key = cache_key("search", "lobster", 10)
    result = cache_inspect(gateway, key)

    assert result.data["key"] == key
    assert "?" in result.data["url"]
    assert "list=search" in result.data["url"]
    assert "srsearch=lobster" in result.data["url"]
    assert result.data["body"] == search_result(hit("Lobster"))


def test_cache_clear_removes_content_but_leaves_the_budget(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on_raw("extracts", page_answer_from_request)
    page(gateway, ["Lobster"])
    key = cache_key("page", False, False, False, "Lobster")

    result = cache_clear(gateway)

    assert result.data == {"removed": 1}
    with pytest.raises(UsageError):
        cache_inspect(gateway, key)
    assert cache_stats(gateway).data["budget"]["used"] == 1


def test_cache_clear_older_than_keeps_a_fresh_entry(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=search", search_result(hit("Lobster")))
    search(gateway, "lobster")
    key = cache_key("search", "lobster", 10)

    result = cache_clear(gateway, older_than="1h")

    assert result.data == {"removed": 0}
    assert cache_inspect(gateway, key).data["key"] == key


# -- parse_duration ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12h", 43_200),
        ("30m", 1_800),
        ("7d", 604_800),
        ("90s", 90),
        ("2w", 1_209_600),
    ],
)
def test_parse_duration_reads_each_unit(text: str, expected: int) -> None:
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["", "w", "1x", "x", "h", "1.h", "-1h", "one h"])
def test_parse_duration_rejects_rubbish(text: str) -> None:
    with pytest.raises(UsageError):
        parse_duration(text)


# -- envelope contract ---------------------------------------------------------------


def test_one_successful_result_of_each_lookup_round_trips_the_envelope(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)
    router.on("list=search", search_result(hit("Lobster"), total=1))
    router.on("list=categorymembers", category_members("Lobster"))
    router.on_raw("extracts", page_answer_from_request)

    results = {
        "prices": prices(gateway, "latest", names=["Abyssal whip"]),
        "search": search(gateway, "lobster"),
        "category": category(gateway, "Members items"),
        "page": page(gateway, ["Lobster"]),
    }

    for result in results.values():
        assert result.ok is True and result.schema_version == 1
        assert Envelope.model_validate_json(result.model_dump_json()) == result


# -- exit codes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [
        (UsageError, EXIT_USAGE),
        (UpstreamError, EXIT_UPSTREAM_ERROR),
        (BucketUnavailableError, 6),
        (RateLimitedError, EXIT_RATE_LIMITED),
        (BudgetExhaustedError, EXIT_BUDGET_EXHAUSTED),
    ],
)
def test_gateway_errors_map_to_their_exit_codes(error_type: type, expected: int) -> None:
    assert error_type("message").exit_code == expected
