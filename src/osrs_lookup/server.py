"""The MCP server: one tool per lookup, each returning the same envelope the CLI prints.

The tools are a contract the etiquette layer sits under: there is no tool that clears the
cache and no tool that raises the request budget, so an autonomous caller cannot bypass
either. Handlers are plain synchronous functions that close over the process settings and a
gateway factory; each call builds its own ``Gateway`` and closes it, so a test can replace
the factory with one that wires a mock transport and recorded sleeps.
"""

from collections.abc import Callable
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from osrs_lookup import lookups, render
from osrs_lookup.config import Settings
from osrs_lookup.errors import GatewayError, UsageError
from osrs_lookup.models import Envelope
from osrs_lookup.service import Gateway

# Every annotation is set on purpose: the SDK leaves the others null, and the protocol's
# default for a destructive tool is true. The existing tools keep their published hints.
TOOL_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

# One published schema for both outcomes: a success envelope and a failure envelope.
ENVELOPE_RESULT = Annotated[CallToolResult, Envelope]

TOOL_ORDER = (
    "osrs_bucket",
    "osrs_page",
    "osrs_search",
    "osrs_category",
    "osrs_prices",
    "osrs_cache_stats",
    "osrs_cache_inspect",
    "osrs_cache_find",
)

STANDARD_HTTP_HOST = "127.0.0.1"
STANDARD_HTTP_PORT = 8000


def _as_list(value: Any) -> list[Any]:
    """Accept one value or a list of values, so a single item needs no array syntax."""
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _wire(envelope: Envelope, renderer: Callable[..., str]) -> CallToolResult:
    """Wrap an envelope: a readable summary in ``content``, and the same JSON envelope as
    ``structured_content``. A failure envelope is marked ``is_error`` but keeps every field,
    so the caller can read ``retryable``, ``recovery`` and ``reset_at`` from it."""
    if envelope.ok:
        summary = renderer(envelope.data, envelope.meta)
    else:
        error = envelope.error
        summary = f"{error.code}: {error.message}"
        if error.recovery:
            summary += f"\nRecovery: {error.recovery}"
        if error.reset_at:
            summary += f"\n{render.next_budget_slot(error.reset_at)}"
    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structured_content=envelope.model_dump(mode="json"),
        is_error=not envelope.ok,
    )


class _Runner:
    """Builds a gateway per call, runs one lookup, closes the gateway, wraps the result.

    A ``GatewayError`` (and only that) becomes a failure envelope on the wire; anything else
    escapes, so the SDK reports it as the crash it is.
    """

    def __init__(self, make_gateway: Callable[[], Gateway]) -> None:
        self._make_gateway = make_gateway

    def __call__(self, lookup, renderer: Callable[..., str], **args: Any) -> CallToolResult:
        try:
            gateway = self._make_gateway()
            try:
                envelope = lookup(gateway, **args)
            finally:
                gateway.close()
        except GatewayError as error:
            envelope = Envelope.failure(error)
        return _wire(envelope, renderer)


def _register(server: MCPServer, runner: _Runner) -> None:
    @server.tool(name="osrs_bucket", annotations=TOOL_ANNOTATIONS)
    def bucket(
        query: Annotated[
            str | None, Field(description="A raw Bucket query, ending in .run().")
        ] = None,
        table: Annotated[
            str | None, Field(description="Table to query (structured query).")
        ] = None,
        select: Annotated[
            list[str] | None, Field(description="Fields to return. Repeat, or comma separated.")
        ] = None,
        where: Annotated[
            list[str] | None, Field(description="FIELD=VALUE, or with !=, >, >=, <, <=, LIKE.")
        ] = None,
        category: Annotated[
            str | None, Field(description='Only rows in this category, e.g. "Category:Foo".')
        ] = None,
        join: Annotated[
            list[str] | None, Field(description="TABLE,FIELD=FIELD to join another table.")
        ] = None,
        order_by: Annotated[
            str | None, Field(description="FIELD, FIELD:asc or FIELD:desc.")
        ] = None,
        limit: Annotated[int | None, Field(description="Row cap (at least 1).")] = None,
        offset: Annotated[int | None, Field(description="Skipped rows (0 or more).")] = None,
        list_tables: Annotated[
            bool, Field(description="List the available tables instead of querying.")
        ] = False,
        describe: Annotated[
            str | None, Field(description="Table name whose fields to describe.")
        ] = None,
        refresh: Annotated[
            bool, Field(description="Fetch once again, ignoring the cached answer.")
        ] = False,
    ) -> ENVELOPE_RESULT:
        """Query the wiki's structured tables. Best effort: the API is unstable upstream."""
        return runner(
            lookups.bucket,
            render.bucket,
            query=query,
            table=table,
            select=select or [],
            where=where or [],
            category=category,
            join=join or [],
            order_by=order_by,
            limit=limit,
            offset=offset,
            list_tables=list_tables,
            describe=describe,
            refresh=refresh,
        )

    @server.tool(name="osrs_page", annotations=TOOL_ANNOTATIONS)
    def page(
        titles: Annotated[list[str], Field(description="Wiki page titles; they are batched.")],
        wikitext: Annotated[
            bool, Field(description="Return wikitext instead of plain text.")
        ] = False,
        intro: Annotated[bool, Field(description="Return only the page introduction.")] = False,
        sections: Annotated[
            bool, Field(description="List a page's sections (one title at a time).")
        ] = False,
        section: Annotated[
            int | None, Field(description="Return one section's wikitext (with one title).")
        ] = None,
        imageinfo: Annotated[
            bool, Field(description="Include file metadata for File pages.")
        ] = False,
        refresh: Annotated[
            bool, Field(description="Fetch once again, ignoring the cached answer.")
        ] = False,
    ) -> ENVELOPE_RESULT:
        """Read wiki pages by title, with text, wikitext, sections or file metadata."""
        return runner(
            lookups.page,
            render.page,
            titles=titles,
            wikitext=wikitext,
            intro=intro,
            sections=sections,
            section=section,
            imageinfo=imageinfo,
            refresh=refresh,
        )

    @server.tool(name="osrs_search", annotations=TOOL_ANNOTATIONS)
    def search(
        query: Annotated[str, Field(description="Text to search page titles and content for.")],
        limit: Annotated[
            int, Field(description="Maximum hits to return, between 1 and 500 (default 10).")
        ] = lookups.DEFAULT_SEARCH_LIMIT,
        refresh: Annotated[
            bool, Field(description="Fetch once again, ignoring the cached answer.")
        ] = False,
    ) -> ENVELOPE_RESULT:
        """Find wiki pages whose titles or text match a query."""
        return runner(lookups.search, render.search, query=query, limit=limit, refresh=refresh)

    @server.tool(name="osrs_category", annotations=TOOL_ANNOTATIONS)
    def category(
        name: Annotated[
            str, Field(description="Category name, with or without the Category: prefix.")
        ],
        limit: Annotated[
            int, Field(description="Maximum members to return, 1 to 500 (default 50).")
        ] = lookups.DEFAULT_CATEGORY_LIMIT,
        refresh: Annotated[
            bool, Field(description="Fetch once again, ignoring the cached answer.")
        ] = False,
    ) -> ENVELOPE_RESULT:
        """List the pages in a wiki category."""
        return runner(lookups.category, render.category, name=name, limit=limit, refresh=refresh)

    @server.tool(name="osrs_prices", annotations=TOOL_ANNOTATIONS)
    def prices(
        endpoint: Annotated[
            str, Field(description='Prices API endpoint: "mapping", "latest", "5m" or "1h".')
        ],
        id: Annotated[
            int | list[int] | None,
            Field(description="Item id, or a list of ids to include."),
        ] = None,
        name: Annotated[
            str | list[str] | None,
            Field(description="Item name, or a list of names to include, exact spelling."),
        ] = None,
        include_all: Annotated[
            bool,
            Field(description="Return every item without a filter. Leaves a large result."),
        ] = False,
        refresh: Annotated[
            bool, Field(description="Fetch once again, ignoring the cached answer.")
        ] = False,
    ) -> ENVELOPE_RESULT:
        """Grand Exchange prices and item names, filtered by id or exact name."""
        ids = _as_list(id)
        # Blank names filter nothing: the lookup strips and drops them, which would turn
        # this call into an unfiltered dump. Normalize before the guard decides.
        names = [text for text in (str(value).strip() for value in _as_list(name)) if text]
        if not ids and not names and not include_all:
            return _wire(
                Envelope.failure(
                    UsageError(
                        "osrs_prices needs at least one id or name to filter by; "
                        "pass include_all=true only when every item is really wanted"
                    )
                ),
                render.prices,
            )
        return runner(
            lookups.prices,
            render.prices,
            endpoint=endpoint,
            ids=ids,
            names=names,
            refresh=refresh,
        )

    @server.tool(name="osrs_cache_stats", annotations=TOOL_ANNOTATIONS)
    def cache_stats() -> ENVELOPE_RESULT:
        """Show cache hit rate, entry counts and the request budget, without a network call."""
        return runner(lookups.cache_stats, render.cache_stats)

    @server.tool(name="osrs_cache_inspect", annotations=TOOL_ANNOTATIONS)
    def cache_inspect(
        key: Annotated[str, Field(description="Exact cache key, e.g. prices:latest.")],
        title: Annotated[
            str | None,
            Field(
                description=(
                    "Optional page title to extract one normalized page record "
                    "from a cached page entry instead of the raw body."
                )
            ),
        ] = None,
    ) -> ENVELOPE_RESULT:
        """Show one cache entry, or one normalized page record when title is given."""
        return runner(lookups.cache_inspect, render.cache_inspect, key=key, title=title)

    @server.tool(
        name="osrs_cache_find",
        annotations=TOOL_ANNOTATIONS.model_copy(update={"open_world_hint": False}),
    )
    def cache_find(
        title: Annotated[str, Field(description="Wiki page title or title fragment.")],
        limit: Annotated[
            int,
            Field(
                ge=1,
                le=lookups.MAX_CACHE_FIND_LIMIT,
                description="Maximum number of matching cached responses.",
            ),
        ] = lookups.DEFAULT_CACHE_FIND_LIMIT,
    ) -> ENVELOPE_RESULT:
        """Find cached page keys, modes and freshness by title. No network calls or page text."""
        return runner(lookups.cache_find, render.cache_find, title=title, limit=limit)


def build_server(
    settings: Settings, gateway_factory: Callable[[], Gateway] | None = None
) -> MCPServer:
    """Build the MCP server with injected settings and an optional gateway factory.

    Tests pass a factory that builds a ``Gateway`` over a mock transport with recorded
    sleeps; the production factory builds one from the process settings for each tool call.
    The tools register in ``TOOL_ORDER``.
    """
    runner = _Runner(gateway_factory if gateway_factory is not None else lambda: Gateway(settings))
    server = MCPServer("osrs-lookup")
    _register(server, runner)
    return server


def serve(
    settings: Settings,
    transport: str = "stdio",
    *,
    host: str = STANDARD_HTTP_HOST,
    port: int = STANDARD_HTTP_PORT,
) -> None:
    """Start the transport. Configuration is resolved by the caller before this starts."""
    server = build_server(settings)
    if transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=host, port=port)


__all__ = ["ENVELOPE_RESULT", "TOOL_ORDER", "TOOL_ANNOTATIONS", "build_server", "serve"]
