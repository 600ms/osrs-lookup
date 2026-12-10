"""The structured table layer: the query compiler, and failure that degrades without lying."""

import pytest

from osrs_lookup import lookups
from osrs_lookup.errors import (
    EXIT_BUCKET_UNAVAILABLE,
    EXIT_RATE_LIMITED,
    EXIT_USAGE,
    BucketUnavailableError,
    BudgetExhaustedError,
    RateLimitedError,
    UsageError,
)
from osrs_lookup.sources import bucket as source
from tests.shapes import (
    BUCKET_ROW,
    bucket_error,
    bucket_rows,
    schema_page,
    table_pages,
    wiki_page,
)

# -- the compiler -----------------------------------------------------------------


def test_structured_flags_compile_to_the_documented_query() -> None:
    query = source.build_query(
        table="infobox_item",
        select=("item_id", "name", "examine"),
        wheres=("high_alch>=1000", "name!=Lobster"),
        joins=("infobox_bonuses,infobox_bonuses.item_id=item_id",),
        order_by="high_alch:desc",
        limit=5,
        offset=10,
    )
    assert query == (
        "bucket('infobox_item').select('item_id','name','examine')"
        ".where('high_alch','>=',1000).where('name','!=','Lobster')"
        ".join('infobox_bonuses','infobox_bonuses.item_id','item_id')"
        ".orderBy('high_alch','DESC').limit(5).offset(10).run()"
    )


def test_a_category_argument_becomes_a_where() -> None:
    query = source.build_query(
        table="infobox_item", select=("name",), category="Category:Ferocious items"
    )
    assert query == "bucket('infobox_item').select('name').where('Category:Ferocious items').run()"


@pytest.mark.parametrize(
    ("condition", "compiled"),
    [
        # A bare number is sent as a number, so it compares numerically against a numeric field.
        ("item_id=377", ".where('item_id','=',377)"),
        # SQL-style doubled quotes and a double-quoted value both become one safe literal.
        ("examine='It''s fine'", ".where('examine','=','It\\'\\'s fine')"),
        ('examine="It\'s fine"', ".where('examine','=','It\\'s fine')"),
        ("name=Robert'); drop table t; --", ".where('name','=','Robert\\'); drop table t; --')"),
        ("name=0; drop table t", ".where('name','=','0; drop table t')"),
    ],
)
def test_values_cannot_break_out_of_a_string_literal(condition: str, compiled: str) -> None:
    assert (
        source.build_query(table="t", select=("a",), wheres=(condition,))
        == "bucket('t').select('a')" + compiled + ".run()"
    )


def test_quotes_and_backslashes_are_escaped_and_a_newline_is_refused() -> None:
    assert source.lua_string("O'Reilly\\Co\nLtd") == "'O\\'Reilly\\\\Co\\nLtd'"
    with pytest.raises(UsageError):
        source.parse_where("name=O'Reilly\\Co\nLtd")
    assert source.parse_where("name=O'Reilly\\Co")[2] == "'O\\'Reilly\\\\Co'"


def test_numbers_stay_unquoted_and_quoted_text_keeps_its_quotes() -> None:
    assert source.parse_where("item_id=377")[2] == "377"
    assert source.parse_where("high_alch=-4.5")[2] == "-4.5"
    # A quoted number is a string the caller chose to quote, so it stays one.
    assert source.parse_where("name='377'")[2] == "'377'"
    assert source.parse_where('name="Lobster"')[2] == "'Lobster'"
    assert source.parse_where("name LIKE %lob%")[1:] == ("LIKE", "'%lob%'")


def test_an_alternate_not_equal_sign_is_normalised() -> None:
    field, operator, value = source.parse_where("members<>yes")
    assert (field, operator, value) == ("members", "!=", "'yes'")


def test_order_and_direction() -> None:
    assert source.parse_order_by("high_alch") == ("high_alch", "ASC")
    assert source.parse_order_by("HIGH_ALCH:desc") == ("high_alch", "DESC")


@pytest.mark.parametrize(
    "arguments",
    [
        {"table": "Infobox Item", "select": ("name",)},
        {"table": "t; drop table x", "select": ("name",)},
        {"table": "t"},
        {"table": "t", "select": ("a b",)},
        {"table": "t", "select": ("a',true)",)},
        {"table": "t", "select": ("a",), "wheres": ("just words",)},
        {"table": "t", "select": ("a",), "wheres": ("1=1",)},
        {"table": "t", "select": ("a",), "order_by": "a;drop"},
        {"table": "t", "select": ("a",), "joins": ("other,left",)},
        {"table": "t", "select": ("a",), "joins": ("other,1=1",)},
    ],
)
def test_text_that_is_not_a_plain_name_or_value_is_refused(arguments: dict) -> None:
    with pytest.raises(UsageError):
        source.build_query(**arguments)


# -- choosing the fallback --------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("bucket('infobox_item').where('page_name','Lobster').run()", "Lobster"),
        ("bucket('infobox_item').where(\"page_name\", 'Lobster').run()", "Lobster"),
        (
            "bucket('infobox_item').where('page_name','Lobster').where('item_id','377').run()",
            "Lobster",
        ),
        ("bucket('infobox_item').where('page_name','O\\'s').run()", "O's"),
        # The form the structured flags compile to.
        ("bucket('infobox_item').where('page_name','=','Lobster').run()", "Lobster"),
        ('bucket(\'infobox_item\').where("page_name","=","Lobster").run()', "Lobster"),
        # An inequality on page_name excludes a page; it does not name one.
        ("bucket('infobox_item').where('page_name','!=','Lobster').run()", None),
        ("bucket('infobox_item').where('name','=','page_name').run()", None),
        ("bucket('infobox_item').select('name').run()", None),
        ("bucket('infobox_item').where('item_id','377').run()", None),
        (
            "bucket('infobox_item').where('page_name','Lobster').where('page_name','Swordfish').run()",
            None,
        ),
    ],
)
def test_only_a_lookup_tied_to_one_page_can_fall_back(query: str, expected: str | None) -> None:
    assert source.page_name_in_query(query) == expected


# -- answers ----------------------------------------------------------------------


def test_rows_come_back_as_the_upstream_sent_them(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    query = "bucket('infobox_item').select('item_id','name').where('item_id','=',377).run()"

    envelope = lookups.bucket(
        gateway, table="infobox_item", select=("item_id", "name"), where=("item_id=377",)
    )

    assert envelope.ok
    assert envelope.data == {"query": query, "rows": [BUCKET_ROW]}
    assert envelope.meta.upstream_requests == 1 and envelope.meta.degraded is False
    sent = router.requests[0].url.params["query"]
    assert sent == query


def test_a_single_page_lookup_falls_back_to_the_raw_page(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", bucket_error("Invalid field name: nope"))
    router.on("action=query", _page_body("Lobster"))

    envelope = lookups.bucket(
        gateway, table="infobox_item", select=("nope",), where=("page_name=Lobster",)
    )

    assert envelope.ok and envelope.meta.degraded is True
    assert envelope.data["rows"] == [] and envelope.data["fallback"] == "page"
    assert "Invalid field name: nope" in envelope.data["reason"]
    assert envelope.data["page"]["title"] == "Lobster"
    assert envelope.data["page"]["wikitext"] == "{{Infobox Item|name=Lobster}}"
    assert envelope.meta.upstream_requests == 2
    assert [request.url.params["action"] for request in router.requests] == ["bucket", "query"]


def test_the_fallback_reuses_a_cached_page(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", bucket_error())
    router.on("action=query", _page_body("Lobster"))

    lookups.page(gateway, ["Lobster"], wikitext=True)
    envelope = lookups.bucket(
        gateway, table="infobox_item", select=("nope",), where=("page_name=Lobster",)
    )

    assert envelope.meta.degraded is True
    assert len(router.requests) == 2
    # One request went to the failed attempt; the page came from the cache.
    assert envelope.meta.upstream_requests == 1 and envelope.meta.cached is True


def test_a_multi_row_query_failure_is_bucket_unavailable_and_never_opens_a_page(
    make_routed,
) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", bucket_error())
    router.on("action=query", _page_body("Lobster"))

    with pytest.raises(BucketUnavailableError) as excinfo:
        lookups.bucket(gateway, table="infobox_item", select=("nope",), where=("members=yes",))

    assert excinfo.value.exit_code == EXIT_BUCKET_UNAVAILABLE
    assert excinfo.value.retryable is True
    assert [request.url.params["action"] for request in router.requests] == ["bucket"]


def test_a_transport_failure_degrades_the_same_way(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", {"nope": 1}, status=500)
    router.on("action=query", _page_body("Lobster"))

    envelope = lookups.bucket(
        gateway, query="bucket('infobox_item').where('page_name','Lobster').run()"
    )

    assert envelope.meta.degraded is True
    assert "HTTP 500" in envelope.data["reason"]


def test_a_rate_limit_stops_the_caller_instead_of_falling_back(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", {"error": "busy"}, status=429, headers={"Retry-After": "600"})
    router.on("action=query", _page_body("Lobster"))

    with pytest.raises(RateLimitedError) as excinfo:
        lookups.bucket(gateway, query="bucket('infobox_item').where('page_name','Lobster').run()")

    assert excinfo.value.exit_code == EXIT_RATE_LIMITED
    assert "Do not retry" in excinfo.value.recovery
    assert len(router.requests) == 1


def test_a_spent_budget_stops_the_caller_instead_of_falling_back(make_routed) -> None:
    gateway, router, _ = make_routed(max_requests=0)
    router.on("action=bucket", bucket_error())
    router.on("action=query", _page_body("Lobster"))

    with pytest.raises(BudgetExhaustedError):
        lookups.bucket(gateway, query="bucket('infobox_item').where('page_name','Lobster').run()")

    assert router.requests == []


def test_an_error_answer_is_never_cached(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", bucket_error())
    router.on("action=query", _page_body("Lobster"))

    lookups.bucket(gateway, query="bucket('infobox_item').where('page_name','Lobster').run()")
    again = lookups.bucket(
        gateway, query="bucket('infobox_item').where('page_name','Lobster').run()"
    )

    assert [request.url.params["action"] for request in router.requests] == [
        "bucket",
        "query",
        "bucket",
    ]
    assert again.meta.upstream_requests == 1 and again.meta.degraded is True


def test_a_fallback_page_that_also_fails_is_bucket_unavailable(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("action=bucket", bucket_error("Invalid field name: nope"))
    router.on("action=query", {}, status=404)

    with pytest.raises(BucketUnavailableError) as excinfo:
        lookups.bucket(gateway, query="bucket('infobox_item').where('page_name','Lobster').run()")

    assert excinfo.value.exit_code == EXIT_BUCKET_UNAVAILABLE
    assert "Invalid field name: nope" in excinfo.value.message
    assert "404" in excinfo.value.message


# -- schema discovery ------------------------------------------------------------


def test_the_table_list_comes_from_the_table_namespace(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on("list=allpages", table_pages("Bucket:Infobox item", "Bucket:Monster weaknesses"))

    envelope = lookups.bucket(gateway, list_tables=True)

    assert envelope.data == {
        "tables": [
            {"name": "infobox_item", "title": "Bucket:Infobox item"},
            {"name": "monster_weaknesses", "title": "Bucket:Monster weaknesses"},
        ]
    }
    assert router.requests[0].url.params["apnamespace"] == "9592"


def test_describe_reads_the_schema_page_of_a_table(make_routed) -> None:
    gateway, router, _ = make_routed()
    fields = {"item_id": {"type": "TEXT", "repeated": True}, "name": {"type": "TEXT"}}
    router.on("rvprop=content", schema_page("Bucket:Infobox item", fields))

    envelope = lookups.bucket(gateway, describe="infobox_item")

    assert envelope.data == {
        "table": "infobox_item",
        "title": "Bucket:Infobox item",
        "fields": fields,
    }
    assert router.requests[0].url.params["titles"] == "Bucket:Infobox item"


def test_describe_refuses_a_missing_table_and_a_bad_name(make_routed) -> None:
    gateway, router, _ = make_routed()
    router.on(
        "rvprop=content",
        {"query": {"pages": [wiki_page("Bucket:Nope", wikitext="", missing=True)]}},
    )

    with pytest.raises(UsageError, match="no table named"):
        lookups.bucket(gateway, describe="nope")
    with pytest.raises(UsageError, match="not a table name"):
        lookups.bucket(gateway, describe="Infobox Item")


# -- input checks -----------------------------------------------------------------


def test_a_raw_query_and_structured_flags_are_not_accepted_together(make_gateway) -> None:
    gateway, _, _ = make_gateway()

    with pytest.raises(UsageError):
        lookups.bucket(gateway, query="bucket('t').run()", table="t", select=("a",))


def test_a_raw_query_must_end_in_run(make_gateway) -> None:
    gateway, _, _ = make_gateway()

    with pytest.raises(UsageError):
        lookups.bucket(gateway, query="bucket('infobox_item').select('name')")


def test_a_structured_query_needs_a_table_and_a_field(make_gateway) -> None:
    gateway, _, _ = make_gateway()

    with pytest.raises(UsageError, match="--from"):
        lookups.bucket(gateway, select=("name",))
    with pytest.raises(UsageError, match="--select"):
        lookups.bucket(gateway, table="infobox_item")


def test_usage_errors_map_to_exit_2() -> None:
    assert UsageError("x").exit_code == EXIT_USAGE


def _page_body(title: str) -> dict:
    return {"query": {"pages": [wiki_page(title, wikitext="{{Infobox Item|name=Lobster}}")]}}
