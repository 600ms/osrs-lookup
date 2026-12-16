"""The MCP server: the fixed tool surface, the envelope on the wire, and the fail-closed start.

Every in-process server is built with injected settings and a gateway factory that wires a
mock transport, so no test contacts an upstream. The one subprocess that is a real server
only receives a call that fails before a request is made, and the other subprocess never
starts the server.
"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp_types import ToolAnnotations

from osrs_lookup import errors, lookups
from osrs_lookup.config import ENV_PREFIX, Settings, load_settings
from osrs_lookup.server import TOOL_ORDER, build_server
from osrs_lookup.service import Gateway
from tests.conftest import TEST_USER_AGENT, Clock, make_settings
from tests.shapes import (
    ABYSSAL_WHIP,
    BUCKET_ROW,
    LATEST,
    LOBSTER,
    MAPPING,
    Router,
    bucket_rows,
    category_members,
    hit,
    pages,
    search_result,
    wiki_page,
)


def make_factory(router: Router, clock: Clock, settings: Settings) -> Callable[[], Gateway]:
    """A gateway per call over the shared router; sleeps are recorded, never performed."""

    def factory() -> Gateway:
        return Gateway(
            settings,
            transport=httpx2.MockTransport(router),
            clock=clock,
            sleep=lambda seconds: None,
            backoff_sleep=lambda seconds: None,
        )

    return factory


def default_server(router: Router, clock: Clock, cache_db: Path) -> object:
    """One server with a route for each of the five lookups."""
    router.on("/mapping", MAPPING)
    router.on("/latest", LATEST)
    router.on("list=search", search_result(hit("Raw lobster")))
    router.on("list=categorymembers", category_members("Raw lobster"))
    router.on("extracts", pages(wiki_page("Raw lobster")))
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    settings = make_settings(cache_db)
    return build_server(settings, make_factory(router, clock, settings))


def call(server: object, name: str, args: dict) -> object:
    async def exchange():
        async with Client(server) as client:
            return await client.call_tool(name, args)

    return asyncio.run(exchange())


def list_tools(server: object) -> list:
    async def listing():
        async with Client(server) as client:
            return (await client.list_tools(cache_mode="refresh")).tools

    return asyncio.run(listing())


def structured_success(result: object) -> dict:
    assert not result.is_error, f"expected success, got {result.structured_content}"
    content = result.structured_content
    assert content["ok"] is True
    return content


def structured_failure(result: object) -> dict:
    assert result.is_error, f"expected a failure, got {result.structured_content}"
    content = result.structured_content
    assert content["ok"] is False
    return content


# -- the fixed tool surface ----------------------------------------------------------


def test_the_tools_list_in_order_with_read_only_annotations(tmp_path, clock) -> None:
    tools = list_tools(default_server(Router(), clock, tmp_path / "cache.db"))
    assert [tool.name for tool in tools] == list(TOOL_ORDER)
    expected = {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
    }
    for tool in tools:
        assert isinstance(tool.annotations, ToolAnnotations)
        for name, value in expected.items():
            assert getattr(tool.annotations, name) is value
        assert tool.annotations.open_world_hint is (tool.name != "osrs_cache_find")


def test_every_tool_advertises_an_input_and_output_schema(tmp_path, clock) -> None:
    tools = list_tools(default_server(Router(), clock, tmp_path / "cache.db"))
    for tool in tools:
        assert isinstance(tool.input_schema, dict)
        assert tool.input_schema["type"] == "object"
        # One published schema covers both outcomes: the envelope and its error body.
        published = json.dumps(tool.output_schema)
        assert isinstance(tool.output_schema, dict)
        assert '"ok"' in published and '"retryable"' in published


@pytest.mark.parametrize("tool_name", list(TOOL_ORDER))
def test_no_tool_or_argument_clears_the_cache_or_raises_the_budget(
    tool_name, tmp_path, clock
) -> None:
    tools = {
        tool.name: tool
        for tool in list_tools(default_server(Router(), clock, tmp_path / "cache.db"))
    }
    assert set(tools) == set(TOOL_ORDER)
    forbidden = {"clear", "older_than", "max_requests", "force", "budget", "reset"}
    properties = set(tools[tool_name].input_schema["properties"])
    assert properties.isdisjoint(forbidden)


# -- success, and a repeat served from cache -----------------------------------------


def test_each_lookup_tool_returns_the_envelope_and_a_repeat_is_cached(tmp_path, clock) -> None:
    router = Router()
    server = default_server(router, clock, tmp_path / "cache.db")
    args = {
        "osrs_bucket": {"query": "bucket('infobox_item').select('name').run()"},
        "osrs_page": {"titles": ["Raw lobster"]},
        "osrs_search": {"query": "raw lobster"},
        "osrs_category": {"name": "Items"},
        "osrs_prices": {"endpoint": "latest", "id": [LOBSTER]},
    }
    for name, arguments in args.items():
        envelope = structured_success(call(server, name, arguments))
        assert envelope["schema_version"] == 1
        assert envelope["meta"]["cached"] is False
    sent = len(router.requests)

    again = structured_success(call(server, "osrs_prices", args["osrs_prices"]))
    assert again["meta"]["cached"] is True
    assert len(router.requests) == sent, "a cache hit must not touch the upstream"


def test_the_cache_tools_read_without_a_request(tmp_path, clock) -> None:
    router = Router()
    server = default_server(router, clock, tmp_path / "cache.db")
    call(server, "osrs_prices", {"endpoint": "mapping", "include_all": True})
    call(server, "osrs_page", {"titles": ["Raw lobster"], "intro": True})
    sent = len(router.requests)

    stats = structured_success(call(server, "osrs_cache_stats", {}))
    assert stats["data"]["budget"]["limit"] >= 1
    entry = structured_success(call(server, "osrs_cache_inspect", {"key": "prices:mapping"}))
    assert entry["data"]["key"] == "prices:mapping"
    assert entry["data"]["body"] == MAPPING
    found = structured_success(call(server, "osrs_cache_find", {"title": "raw lobster"}))
    assert found["data"]["entries"][0]["mode"] == "intro"
    assert found["data"]["entries"][0]["titles"] == ["Raw lobster"]
    assert found["data"]["entries"][0]["matched_titles"] == ["Raw lobster"]
    assert found["meta"]["upstream_requests"] == 0
    page_key = found["data"]["entries"][0]["key"]
    extracted = structured_success(
        call(server, "osrs_cache_inspect", {"key": page_key, "title": "raw_lobster"})
    )
    assert "body" not in extracted["data"]
    assert extracted["data"]["page"]["title"] == "Raw lobster"
    assert len(router.requests) == sent


def test_prices_takes_a_single_value_where_a_list_worked_before(tmp_path, clock) -> None:
    router = Router()
    server = default_server(router, clock, tmp_path / "cache.db")

    by_name = structured_success(
        call(server, "osrs_prices", {"endpoint": "latest", "name": "Lobster"})
    )
    assert [item["id"] for item in by_name["data"]["items"]] == [LOBSTER]

    by_id = structured_success(call(server, "osrs_prices", {"endpoint": "latest", "id": LOBSTER}))
    assert [item["id"] for item in by_id["data"]["items"]] == [LOBSTER]


def test_an_unfiltered_prices_call_is_refused_until_include_all_is_set(tmp_path, clock) -> None:
    router = Router()
    server = default_server(router, clock, tmp_path / "cache.db")

    envelope = structured_failure(call(server, "osrs_prices", {"endpoint": "latest"}))
    assert envelope["error"]["code"] == "usage_error"
    assert "include_all" in envelope["error"]["message"]
    assert envelope["meta"]["upstream_requests"] == 0
    assert not router.requests, "a refused call must not touch the upstream"

    everything = structured_success(
        call(server, "osrs_prices", {"endpoint": "latest", "include_all": True})
    )
    assert {item["id"] for item in everything["data"]["items"]} == {LOBSTER, ABYSSAL_WHIP}


def test_blank_price_names_are_refused_like_an_unfiltered_call(tmp_path, clock) -> None:
    """A blank-only name list filters nothing downstream and must not pass the guard."""
    router = Router()
    server = default_server(router, clock, tmp_path / "cache.db")

    for arguments in (
        {"endpoint": "latest", "name": " "},
        {"endpoint": "latest", "name": ["", "  "]},
        {"endpoint": "mapping", "name": ""},
    ):
        envelope = structured_failure(call(server, "osrs_prices", arguments))
        assert envelope["error"]["code"] == "usage_error"
        assert "include_all" in envelope["error"]["message"]
        assert envelope["meta"]["upstream_requests"] == 0
    assert not router.requests, "a refused call must not touch the upstream"


# -- failures on the wire ------------------------------------------------------------


def test_a_usage_error_returns_the_failure_envelope(tmp_path, clock) -> None:
    server = default_server(Router(), clock, tmp_path / "cache.db")
    envelope = structured_failure(call(server, "osrs_prices", {"endpoint": "nope"}))
    assert envelope["error"]["code"] == "usage_error"
    assert envelope["error"]["retryable"] is True  # a usage error is not terminal
    assert envelope["meta"]["upstream_requests"] == 0


def test_a_rate_limit_is_not_retryable_and_carries_recovery(tmp_path, clock) -> None:
    router = Router()
    router.on_raw(
        "list=search", lambda request: httpx2.Response(429, json={}, headers={"Retry-After": "600"})
    )
    settings = make_settings(tmp_path / "cache.db")
    server = build_server(settings, make_factory(router, clock, settings))
    envelope = structured_failure(call(server, "osrs_search", {"query": "raw lobster"}))
    assert envelope["error"]["code"] == "rate_limited"
    assert envelope["error"]["retryable"] is False
    assert envelope["error"]["recovery"]
    assert envelope["error"]["reset_at"] is None


def test_a_spent_budget_is_not_retryable_and_carries_reset_at(tmp_path, clock) -> None:
    router = Router()
    router.on("list=search", search_result(hit("Raw lobster")))
    settings = make_settings(tmp_path / "cache.db", max_requests=2)
    server = build_server(settings, make_factory(router, clock, settings))
    # Two uncached searches spend the budget of two; the third trips the terminal rule.
    for query in ("raw lobster", "raw shark"):
        structured_success(call(server, "osrs_search", {"query": query}))
    result = call(server, "osrs_search", {"query": "cooked shark"})
    envelope = structured_failure(result)
    assert envelope["error"]["code"] == "budget_exhausted"
    assert envelope["error"]["retryable"] is False
    assert envelope["error"]["reset_at"] is not None
    assert "Next request slot may open at" in result.content[0].text
    assert "another caller may use it first" in envelope["error"]["recovery"]


def test_envelope_codes_and_the_cli_exit_code_map_agree(tmp_path, clock) -> None:
    spend_router = Router()
    spend_router.on("list=search", search_result(hit("Raw lobster")))
    rate_router = Router()
    rate_router.on_raw(
        "list=search", lambda request: httpx2.Response(429, json={}, headers={"Retry-After": "600"})
    )
    rate_settings = make_settings(tmp_path / "rate.db")
    budget_settings = make_settings(tmp_path / "budget.db", max_requests=2)
    budget_server = build_server(
        budget_settings, make_factory(spend_router, clock, budget_settings)
    )
    # Two uncached searches spend the budget of two; the third trips the terminal rule.
    for query in ("raw lobster", "raw shark"):
        structured_success(call(budget_server, "osrs_search", {"query": query}))
    assert {
        structured_failure(
            call(
                default_server(Router(), clock, tmp_path / "usage.db"),
                "osrs_prices",
                {"endpoint": "nope"},
            )
        )["error"]["code"],
        structured_failure(
            call(
                build_server(rate_settings, make_factory(rate_router, clock, rate_settings)),
                "osrs_search",
                {"query": "raw lobster"},
            )
        )["error"]["code"],
        structured_failure(call(budget_server, "osrs_search", {"query": "cooked shark"}))["error"][
            "code"
        ],
    } == {"usage_error", "rate_limited", "budget_exhausted"}
    assert errors.EXIT_CODES["usage_error"] == errors.EXIT_USAGE
    assert errors.EXIT_CODES["rate_limited"] == errors.EXIT_RATE_LIMITED
    assert errors.EXIT_CODES["budget_exhausted"] == errors.EXIT_BUDGET_EXHAUSTED


# -- real stdio ------------------------------------------------------------------------


def _isolated_environ(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        key: value for key, value in os.environ.items() if not key.upper().startswith(ENV_PREFIX)
    }
    env["OSRS_LOOKUP_USER_AGENT"] = TEST_USER_AGENT
    env["OSRS_LOOKUP_CACHE"] = str(tmp_path / "cache.db")
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg-cache")
    for name in ("appdata", "localdata"):
        (tmp_path / name).mkdir(exist_ok=True)
    env.update(extra)
    return env


SERVER_ARGS = [sys.executable, "-c", "from osrs_lookup.cli import app; app()", "mcp"]


def test_over_real_stdio_a_usage_error_arrives_without_touching_the_upstream(tmp_path) -> None:
    async def session() -> tuple[list[str], object]:
        params = StdioServerParameters(
            command=SERVER_ARGS[0], args=SERVER_ARGS[1:], env=_isolated_environ(tmp_path)
        )
        async with Client(params) as client:
            listing = await client.list_tools(cache_mode="refresh")
            result = await client.call_tool("osrs_prices", {"endpoint": "nope"})
        return [tool.name for tool in listing.tools], result

    names, result = asyncio.run(session())
    assert names == list(TOOL_ORDER)
    envelope = structured_failure(result)
    assert envelope["error"]["code"] == "usage_error"


def test_mcp_exits_two_without_a_contact(tmp_path) -> None:
    env = _isolated_environ(tmp_path)
    env.pop("OSRS_LOOKUP_USER_AGENT")
    process = subprocess.run(SERVER_ARGS, env=env, capture_output=True, text=True, timeout=120)
    assert process.returncode == errors.EXIT_USAGE
    assert process.stdout == "", "a config failure must not put noise on the protocol stream"
    failure = json.loads(process.stderr)
    assert failure["ok"] is False
    assert failure["error"]["code"] == "config_error"


def test_the_settings_path_the_command_uses_resolves_the_test_configuration() -> None:
    settings = load_settings(
        environ={
            "OSRS_LOOKUP_USER_AGENT": TEST_USER_AGENT,
        },
        platform="win32",
    )
    assert settings.user_agent == TEST_USER_AGENT
    assert lookups.DEFAULT_SEARCH_LIMIT > 0


# -- real Streamable HTTP -------------------------------------------------------------


def test_serve_builds_the_streamable_http_app_and_it_answers(tmp_path) -> None:
    """The transport the serve command starts: the real app, driven in-process.

    `serve` runs this Starlette app on a local port. Here the same app answers without a
    socket: a stream request is refused without a session, an initialize handshake names
    the server, and a foreign Host header is turned away.
    """
    router = Router()
    settings = make_settings(tmp_path / "cache.db")
    server = build_server(settings, make_factory(router, Clock(), settings))
    app = server.streamable_http_app()

    async def exchange() -> tuple[object, object, object]:
        async with server.session_manager.run():
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8000"
            ) as client:
                plain = await client.get("/mcp")
                foreign = await client.get("/mcp", headers={"Host": "evil.example.com"})
                initialize = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "0"},
                        },
                    },
                    headers={"Accept": "application/json, text/event-stream"},
                )
        return plain, foreign, initialize

    plain, foreign, initialize = asyncio.run(exchange())
    assert plain.status_code == 400
    assert "Missing session ID" in plain.text
    assert foreign.status_code == 421
    assert "Invalid Host header" in foreign.text
    assert initialize.status_code == 200
    assert initialize.headers["content-type"].startswith("text/event-stream")
    assert '"name":"osrs-lookup"' in initialize.text
