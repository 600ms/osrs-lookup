"""The command line: one thin command per lookup, sharing the service layer with the MCP tools."""

import inspect
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import typer

from osrs_lookup import __version__, lookups, render
from osrs_lookup import skill as skill_module
from osrs_lookup.config import load_settings
from osrs_lookup.errors import (
    EXIT_CODES,
    EXIT_OK,
    EXIT_UPSTREAM_ERROR,
    EXIT_USAGE,
    GatewayError,
    UsageError,
)
from osrs_lookup.models import Envelope
from osrs_lookup.service import Gateway

app = typer.Typer(
    help="Look up OSRS wiki and Grand Exchange data through a cached, rate-limited gateway.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)
cache = typer.Typer(help="Find, inspect and clear cached responses.", no_args_is_help=True)
app.add_typer(cache, name="cache")


def _configure_stdio() -> None:
    """Reconfigure non-UTF-8 text streams so piped output on Windows never crashes on Unicode."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
        if encoding == "utf-8":
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _version_callback(value: bool) -> None:
    if value:
        _configure_stdio()
        print(f"osrs-lookup {__version__}")
        raise typer.Exit(EXIT_OK)


@app.callback()
def _cli_callback(
    version: bool = typer.Option(
        False,
        "-V",
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the package version and exit.",
    ),
) -> None:
    """Prepare standard streams before any command runs."""
    _configure_stdio()


@dataclass(frozen=True)
class Call:
    """The options every lookup command shares."""

    json_output: bool
    refresh: bool
    max_requests: int | None


Action = Callable[[Gateway], Envelope]
Renderer = Callable[..., str]


# The command line form of the options every lookup command shares.
SHARED_OPTIONS: dict[str, Callable[[], Any]] = {
    "json_output": lambda: typer.Option(
        False, "--json", help="Print the result as a JSON envelope."
    ),
    "refresh": lambda: typer.Option(
        False,
        "--refresh",
        help="Fetch again once, whatever the cache holds. Still rate limited and budgeted.",
    ),
    "max_requests": lambda: typer.Option(
        None,
        "--max-requests",
        min=0,
        help="Raise the request budget for this one run. Meant for a person at a terminal.",
    ),
}


def lookup_options(fn):
    """Give the shared options their command line form.

    A command declares ``json_output``, ``refresh`` and ``max_requests`` like any other
    parameters, with plain defaults, so it stays an ordinary callable outside Typer. This
    decorator replaces those defaults with the matching options from ``SHARED_OPTIONS``.
    """
    signature = inspect.signature(fn)
    missing = [name for name in SHARED_OPTIONS if name not in signature.parameters]
    if missing:
        raise TypeError(f"{fn.__name__} is missing the shared parameters {', '.join(missing)}")
    parameters = [
        (
            param.replace(default=SHARED_OPTIONS[param.name]())
            if param.name in SHARED_OPTIONS
            else param
        )
        for param in signature.parameters.values()
    ]
    fn.__signature__ = signature.replace(parameters=parameters)
    return fn


def emit(envelope: Envelope, as_json: bool, renderer: Renderer) -> int:
    """Print the result and return the process exit code."""
    _configure_stdio()
    if as_json:
        print(envelope.model_dump_json())
    elif envelope.ok:
        print(renderer(envelope.data, envelope.meta))
        for note in render.envelope_notes(envelope):
            print(f"[{note}]", file=sys.stderr)
    else:
        error = envelope.error
        print(f"{error.code}: {error.message}", file=sys.stderr)
        if error.recovery:
            print(f"Recovery: {error.recovery}", file=sys.stderr)
        if error.reset_at:
            print(render.next_budget_slot(error.reset_at), file=sys.stderr)
    return EXIT_OK if envelope.ok else EXIT_CODES.get(envelope.error.code, EXIT_UPSTREAM_ERROR)


def run(call: Call, action: Action, renderer: Renderer) -> None:
    try:
        settings = load_settings()
        if call.max_requests is not None:
            settings = settings.with_max_requests(call.max_requests)
    except GatewayError as error:
        raise typer.Exit(emit(Envelope.failure(error), call.json_output, renderer)) from error
    gateway = Gateway(settings)
    try:
        try:
            envelope = action(gateway)
        except GatewayError as error:
            envelope = Envelope.failure(error)
    finally:
        gateway.close()
    raise typer.Exit(emit(envelope, call.json_output, renderer))


# -- lookups ----------------------------------------------------------------------


@app.command()
@lookup_options
def prices(
    endpoint: str,
    json_output: bool = False,
    refresh: bool = False,
    max_requests: int | None = None,
    id: list[int] = typer.Option([], "--id", help="Item id. Repeat for several items."),
    name: list[str] = typer.Option([], "--name", help="Item name. Repeat for several."),
) -> None:
    """Grand Exchange data. Endpoints: mapping, latest, 5m, 1h."""
    run(
        Call(json_output, refresh, max_requests),
        lambda g: lookups.prices(g, endpoint, ids=id, names=name, refresh=refresh),
        render.prices,
    )


@app.command()
@lookup_options
def search(
    query: str,
    json_output: bool = False,
    refresh: bool = False,
    max_requests: int | None = None,
    limit: int = typer.Option(lookups.DEFAULT_SEARCH_LIMIT, "--limit", min=1, max=500),
) -> None:
    """Find wiki pages whose titles or text match a query."""
    run(
        Call(json_output, refresh, max_requests),
        lambda g: lookups.search(g, query, limit=limit, refresh=refresh),
        render.search,
    )


@app.command()
@lookup_options
def category(
    name: str,
    json_output: bool = False,
    refresh: bool = False,
    max_requests: int | None = None,
    limit: int = typer.Option(lookups.DEFAULT_CATEGORY_LIMIT, "--limit", min=1, max=500),
) -> None:
    """List the pages in a wiki category."""
    run(
        Call(json_output, refresh, max_requests),
        lambda g: lookups.category(g, name, limit=limit, refresh=refresh),
        render.category,
    )


@app.command()
@lookup_options
def page(
    titles: list[str] = typer.Argument(..., help="One or more wiki page titles."),
    json_output: bool = False,
    refresh: bool = False,
    max_requests: int | None = None,
    wikitext: bool = typer.Option(
        False, "--wikitext", help="Return wikitext instead of plain text."
    ),
    intro: bool = typer.Option(False, "--intro", help="Return only the page introduction."),
    sections: bool = typer.Option(False, "--sections", help="List a page's sections (one title)."),
    section: int | None = typer.Option(
        None, "--section", help="Return one section's wikitext (one title)."
    ),
    imageinfo: bool = typer.Option(
        False, "--imageinfo", help="Include file metadata for File pages."
    ),
) -> None:
    """Read wiki pages. Pass several titles at once; they are fetched in one batch."""
    run(
        Call(json_output, refresh, max_requests),
        lambda g: lookups.page(
            g,
            titles,
            wikitext=wikitext,
            intro=intro,
            sections=sections,
            section=section,
            imageinfo=imageinfo,
            refresh=refresh,
        ),
        render.page,
    )


@app.command()
@lookup_options
def bucket(
    json_output: bool = False,
    refresh: bool = False,
    max_requests: int | None = None,
    query: str | None = typer.Option(None, "--query", help="A raw Bucket query."),
    query_file: str | None = typer.Option(
        None, "--query-file", help="Read the query from a file, or '-' for standard input."
    ),
    from_table: str | None = typer.Option(
        None, "--from", help="Table to query (structured flags)."
    ),
    select: list[str] = typer.Option(
        [], "--select", help="Fields to return. Repeat, or pass several comma separated."
    ),
    where: list[str] = typer.Option(
        [],
        "--where",
        help="FIELD=VALUE, or FIELD with !=, >, >=, <, <=, LIKE. Repeat for several.",
    ),
    category: str | None = typer.Option(
        None, "--category", help="Only rows in this category, e.g. 'Category:Foo'."
    ),
    join: list[str] = typer.Option(
        [], "--join", help="TABLE,FIELD=FIELD to join another table. Repeat for several."
    ),
    order_by: str | None = typer.Option(None, "--order-by", help="FIELD, FIELD:asc or FIELD:desc."),
    limit: int | None = typer.Option(None, "--limit", min=1),
    offset: int | None = typer.Option(None, "--offset", min=0),
    list_tables: bool = typer.Option(False, "--list", help="List the available tables."),
    describe: str | None = typer.Option(
        None, "--describe", help="Show a table's fields and their types."
    ),
) -> None:
    """Query the wiki's structured tables. Best effort: the API is unstable upstream."""
    if query_file is not None:
        if query is not None:
            raise typer.BadParameter("pass --query or --query-file, not both")
        query = _read_query_file(query_file)
    run(
        Call(json_output, refresh, max_requests),
        lambda g: lookups.bucket(
            g,
            query=query,
            table=from_table,
            select=select,
            where=where,
            category=category,
            join=join,
            order_by=order_by,
            limit=limit,
            offset=offset,
            list_tables=list_tables,
            describe=describe,
            refresh=refresh,
        ),
        render.bucket,
    )


def _read_query_file(path: str) -> str:
    if path == "-":
        raw = sys.stdin.buffer.read()
    else:
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            raise typer.BadParameter(f"cannot read the query file: {exc}") from exc
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        raise typer.BadParameter("the query is empty")
    return text


# -- MCP server --------------------------------------------------------------------


def _run_mcp(transport: str, **options: Any) -> None:
    """Resolve settings first, then serve. A config failure exits 2 before anything starts."""
    try:
        settings = load_settings()
    except GatewayError as error:
        print(Envelope.failure(error).model_dump_json(), file=sys.stderr)
        raise typer.Exit(EXIT_USAGE) from error
    # Imported here so a one-shot lookup does not also load the MCP stack.
    from osrs_lookup.server import serve as start_mcp

    start_mcp(settings, transport, **options)


@app.command()
def mcp() -> None:
    """Serve the MCP tools over stdio. The transport MCP hosts launch."""
    _run_mcp("stdio")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Interface to bind for local use."),
    port: int = typer.Option(8000, "--port", help="Port to bind."),
) -> None:
    """Serve the MCP tools over Streamable HTTP. Meant to run on the local machine only."""
    _run_mcp("streamable-http", host=host, port=port)


# -- cache -------------------------------------------------------------------------


@cache.command("stats")
def cache_stats(
    json_output: bool = typer.Option(False, "--json", help="Print a JSON envelope."),
) -> None:
    """Show hit rate, entry counts, upstream request totals and the budget."""
    run(Call(json_output, False, None), lookups.cache_stats, render.cache_stats)


@cache.command("inspect")
def cache_inspect(
    key: str,
    title: str | None = typer.Option(
        None,
        "--title",
        help="Extract one normalized page record by title from a cached page entry.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Print a JSON envelope."),
) -> None:
    """Show one cache entry, or extract one normalized page record with --title."""
    run(
        Call(json_output, False, None),
        lambda g: lookups.cache_inspect(g, key, title=title),
        render.cache_inspect,
    )


@cache.command("find")
def cache_find(
    title: str = typer.Argument(..., help="Wiki page title or title fragment."),
    limit: int = typer.Option(
        lookups.DEFAULT_CACHE_FIND_LIMIT,
        "--limit",
        min=1,
        max=lookups.MAX_CACHE_FIND_LIMIT,
        help="Maximum number of matching cached responses.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Print a JSON envelope."),
) -> None:
    """Find cached page responses by title without contacting the wiki."""
    run(
        Call(json_output, False, None),
        lambda g: lookups.cache_find(g, title, limit),
        render.cache_find,
    )


@cache.command("clear")
def cache_clear(
    json_output: bool = typer.Option(False, "--json", help="Print a JSON envelope."),
    older_than: str | None = typer.Option(
        None, "--older-than", help="Remove only entries fetched longer ago than this, e.g. 12h."
    ),
) -> None:
    """Remove cached content. The limiter and the budget are never reset."""
    run(
        Call(json_output, False, None),
        lambda g: lookups.cache_clear(g, older_than),
        render.cache_clear,
    )


# -- skill -------------------------------------------------------------------------


def _skill_usage(message: str, json_output: bool) -> int:
    """Report a skill problem as a usage error and return the exit code."""
    error = UsageError(message)
    if json_output:
        print(Envelope.failure(error).model_dump_json())
    else:
        print(f"{error.code}: {error.message}", file=sys.stderr)
    return EXIT_USAGE


@app.command()
def skill(
    check: str | None = typer.Option(
        None, "--check", help="Check a placed copy of the skill against the package's copy."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print a JSON envelope."),
) -> None:
    """Print the canonical skill text, or check a placed copy. No contact or cache needed."""
    if check is None:
        try:
            canonical = skill_module.canonical_skill_bytes()
        except GatewayError as error:
            raise typer.Exit(_skill_usage(error.message, json_output)) from error
        sys.stdout.buffer.write(canonical)
        sys.stdout.buffer.flush()
        raise typer.Exit(EXIT_OK)
    try:
        with open(check, "rb") as handle:
            placed = handle.read()
    except OSError as error:
        message = f"cannot read the placed skill: {error}"
        raise typer.Exit(_skill_usage(message, json_output)) from error
    try:
        canonical = skill_module.canonical_skill_bytes()
        result = skill_module.compare(placed, canonical)
    except GatewayError as error:
        raise typer.Exit(_skill_usage(error.message, json_output)) from error
    if json_output:
        print(Envelope.success(result).model_dump_json())
    else:
        print(skill_module.summarize(result))
        for difference in result.differences:
            print(f"- {difference}")
    raise typer.Exit(EXIT_OK if result.identical else EXIT_USAGE)


def main() -> None:
    _configure_stdio()
    app()


if __name__ == "__main__":
    main()
