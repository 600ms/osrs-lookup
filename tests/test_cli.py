"""The command line through Typer's in-process test runner, with a mock upstream transport.

Two injections happen in every in-process test: the environment is rebuilt so the developer's
real settings and user config file are never read, and ``osrs_lookup.cli.Gateway`` is replaced
with a factory that wires the gateway to a ``Router``. The one subprocess test injects nothing
and proves the tool refuses to run without a configured contact.
"""

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx2
import pytest
from typer.testing import CliRunner

from osrs_lookup import __version__
from osrs_lookup.cache import Cache
from osrs_lookup.cli import app
from osrs_lookup.models import Envelope
from osrs_lookup.sources import WIKI_API, cache_key
from osrs_lookup.sources import mediawiki as wiki
from tests.conftest import TEST_USER_AGENT
from tests.shapes import (
    BUCKET_ROW,
    LATEST,
    MAPPING,
    Router,
    bucket_error,
    bucket_rows,
    category_members,
    hit,
    pages,
    search_result,
    wiki_page,
)


def _blanked_env() -> dict[str, str]:
    """Empty every OSRS_LOOKUP_ variable the developer's shell may already carry."""
    return {key: "" for key in os.environ if key.upper().startswith("OSRS_LOOKUP_")}


def make_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """Isolated settings: a known user agent, a cache file in the test's space, no user config."""
    env = _blanked_env()
    env.update(
        {
            "OSRS_LOOKUP_USER_AGENT": TEST_USER_AGENT,
            "OSRS_LOOKUP_CACHE": str(tmp_path / "cache.db"),
            "OSRS_LOOKUP_MAX_REQUESTS": "20",
            "APPDATA": str(tmp_path / "appdata"),
            "LOCALAPPDATA": str(tmp_path / "localappdata"),
            "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
            "XDG_CACHE_HOME": str(tmp_path / "xdg-cache"),
        }
    )
    env.update(extra)
    return env


class CliClient:
    """Runs the app in process with the environment and the transport injected."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self._monkeypatch = monkeypatch

    def route_and_run(self, router: Router, args: list[str], **invoke_kwargs: object):
        from osrs_lookup.service import Gateway

        def build(settings: object) -> Gateway:
            return Gateway(
                settings,  # type: ignore[arg-type]
                transport=httpx2.MockTransport(router),
                sleep=lambda seconds: None,
                backoff_sleep=lambda seconds: None,
            )

        self._monkeypatch.setattr("osrs_lookup.cli.Gateway", build)
        return CliRunner().invoke(
            app, args, env=make_env(self.tmp_path), catch_exceptions=False, **invoke_kwargs
        )

    def run(self, args: list[str], **invoke_kwargs: object) -> object:
        return self.route_and_run(Router(), args, **invoke_kwargs)


def json_envelope(result) -> Envelope:
    return Envelope.model_validate_json(result.stdout.strip())


def bucket_query(url: str) -> str:
    return unquote(parse_qs(urlparse(url).query)["query"][0])


def sent_queries(router: Router) -> list[str]:
    return [bucket_query(str(request.url)) for request in router.requests]


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliClient:
    return CliClient(tmp_path, monkeypatch)


def route_and_run(cli: CliClient, router: Router, *args: str, **invoke_kwargs: object):
    return cli.route_and_run(router, list(args), **invoke_kwargs)


# -- json envelopes ---------------------------------------------------------------


def test_prices_json_envelope(cli: CliClient) -> None:
    router = Router()
    router.on("mapping", MAPPING)
    router.on("latest", LATEST)
    result = route_and_run(cli, router, "prices", "latest", "--id", "377", "--json")
    assert result.exit_code == 0
    envelope = json_envelope(result)
    assert envelope.ok is True
    assert envelope.schema_version == 1
    assert [item["id"] for item in envelope.data["items"]] == [377]


def test_search_json_envelope(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(hit("Raw lobster", pageid=9), total=3))
    result = route_and_run(cli, router, "search", "raw lobster", "--json")
    assert result.exit_code == 0
    envelope = json_envelope(result)
    assert envelope.ok is True
    assert envelope.schema_version == 1
    assert envelope.data["query"] == "raw lobster"
    assert envelope.data["total_hits"] == 3


def test_category_json_envelope(cli: CliClient) -> None:
    router = Router()
    router.on("list=categorymembers", category_members("Lobster", "Raw lobster"))
    result = route_and_run(cli, router, "category", "Food", "--json")
    assert result.exit_code == 0
    envelope = json_envelope(result)
    assert envelope.ok is True
    assert envelope.schema_version == 1
    assert envelope.data["category"] == "Category:Food"
    assert [member["title"] for member in envelope.data["members"]] == ["Lobster", "Raw lobster"]


def test_page_json_envelope(cli: CliClient) -> None:
    router = Router()
    router.on("titles=Raw", pages(wiki_page("Raw lobster", extract="A crustacean.")))
    result = route_and_run(cli, router, "page", "Raw lobster", "--json")
    assert result.exit_code == 0
    envelope = json_envelope(result)
    assert envelope.ok is True
    assert envelope.schema_version == 1
    assert envelope.data["pages"][0]["title"] == "Raw lobster"


def test_bucket_json_envelope(cli: CliClient) -> None:
    router = Router()
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    result = route_and_run(
        cli, router, "bucket", "--from", "infobox_item", "--select", "name", "--json"
    )
    assert result.exit_code == 0
    envelope = json_envelope(result)
    assert envelope.ok is True
    assert envelope.schema_version == 1
    assert envelope.data["rows"] == [BUCKET_ROW]


# -- text output and notes --------------------------------------------------------


def test_text_mode_table_on_stdout_notes_on_stderr(cli: CliClient) -> None:
    router = Router()
    router.on(
        "list=search", search_result(hit("Raw lobster", pageid=9, snippet="good with butter"))
    )
    result = route_and_run(cli, router, "search", "raw lobster")
    assert result.exit_code == 0
    assert "Raw lobster" in result.stdout
    assert "1 pages match" in result.stdout or "pages match 'raw lobster'" in result.stdout
    assert "[fetched," in result.stderr
    assert "[fetched," not in result.stdout
    assert result.stderr.count("[") == result.stderr.count("]")


def test_error_text_goes_to_stderr(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(), status=500)
    result = route_and_run(cli, router, "search", "raw lobster")
    assert result.exit_code == 5
    assert result.stdout == ""
    assert "upstream_error" in result.stderr
    assert "the upstream returned HTTP 500" in result.stderr


# -- exit codes -------------------------------------------------------------------


def test_usage_error_exits_2(cli: CliClient) -> None:
    router = Router()
    result = route_and_run(cli, router, "prices", "bogus-endpoint", "--json")
    assert result.exit_code == 2
    envelope = json_envelope(result)
    assert envelope.error is not None
    assert envelope.error.code == "usage_error"


def test_page_without_title_exits_2(cli: CliClient) -> None:
    result = cli.run(["page"])
    assert result.exit_code == 2
    assert "Missing argument" in result.stderr


def test_no_contact_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def build(settings: object):
        raise AssertionError("no gateway may be built without a configured contact")

    monkeypatch.setattr("osrs_lookup.cli.Gateway", build)
    env = _blanked_env()
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localappdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg-cache")
    result = CliRunner().invoke(app, ["search", "x"], env=env)
    assert result.exit_code == 2
    assert "no contact is configured" in result.stderr


def test_rate_limited_429_exits_3(cli: CliClient) -> None:
    router = Router()
    router.on("latest", LATEST, status=429, headers={"Retry-After": "600"})
    result = route_and_run(cli, router, "prices", "latest", "--id", "377", "--json")
    assert result.exit_code == 3
    assert len(router.requests) == 1
    envelope = json_envelope(result)
    assert envelope.error is not None
    assert envelope.error.code == "rate_limited"
    assert envelope.error.retryable is False


def test_budget_spent_exits_4(cli: CliClient) -> None:
    result = route_and_run(
        cli, Router(), "prices", "latest", "--id", "377", "--max-requests", "0", "--json"
    )
    assert result.exit_code == 4
    envelope = json_envelope(result)
    assert envelope.error is not None
    assert envelope.error.code == "budget_exhausted"
    assert envelope.error.retryable is False


def test_upstream_500_exits_5(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(), status=500)
    result = route_and_run(cli, router, "search", "raw lobster", "--json")
    assert result.exit_code == 5
    envelope = json_envelope(result)
    assert envelope.error is not None
    assert envelope.error.code == "upstream_error"


def test_bucket_multi_row_failure_exits_6(cli: CliClient) -> None:
    router = Router()
    router.on("action=bucket", bucket_error("Invalid field name: nope"))
    result = route_and_run(
        cli,
        router,
        "bucket",
        "--from",
        "infobox_item",
        "--select",
        "name",
        "--where",
        "item_id=4151",
        "--json",
    )
    assert result.exit_code == 6
    assert len(router.requests) == 1
    envelope = json_envelope(result)
    assert envelope.error is not None
    assert envelope.error.code == "bucket_unavailable"


# -- repeatable options -----------------------------------------------------------


def test_prices_id_and_name_repeat(cli: CliClient) -> None:
    router = Router()
    router.on("mapping", MAPPING)
    result = route_and_run(
        cli, router, "prices", "mapping", "--id", "4151", "--id", "377", "--json"
    )
    assert result.exit_code == 0
    assert sorted(item["id"] for item in json_envelope(result).data["items"]) == [377, 4151]

    router.requests.clear()
    result = route_and_run(
        cli, router, "prices", "mapping", "--name", "Lobster", "--name", "Abyssal whip", "--json"
    )
    assert result.exit_code == 0
    names = [item["name"] for item in json_envelope(result).data["items"]]
    assert names == ["Lobster", "Abyssal whip"]


def test_select_forms_agree(cli: CliClient) -> None:
    router = Router()
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    combined = route_and_run(
        cli, router, "bucket", "--from", "infobox_item", "--select", "name,item_id", "--json"
    )
    assert combined.exit_code == 0

    separate = route_and_run(
        cli,
        router,
        "bucket",
        "--from",
        "infobox_item",
        "--select",
        "name",
        "--select",
        "item_id",
        "--refresh",
        "--json",
    )
    assert separate.exit_code == 0
    first, second = sent_queries(router)
    assert first.endswith(".run()")
    assert first == second
    assert "name" in first and "item_id" in first


def test_where_repeat(cli: CliClient) -> None:
    router = Router()
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    result = route_and_run(
        cli,
        router,
        "bucket",
        "--from",
        "infobox_item",
        "--select",
        "page_name",
        "--where",
        "members=no",
        "--where",
        "item_id=377",
        "--json",
    )
    assert result.exit_code == 0
    (query,) = sent_queries(router)
    assert query.count(".where(") == 2
    assert "'members'" in query and "'item_id'" in query


# -- query file -------------------------------------------------------------------


def test_query_file_stdin(cli: CliClient) -> None:
    router = Router()
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    result = cli.route_and_run(
        router, ["bucket", "--query-file", "-", "--json"], input=b"bucket('infobox_item').run()"
    )
    assert result.exit_code == 0
    (query,) = sent_queries(router)
    assert query == "bucket('infobox_item').run()"
    envelope = json_envelope(result)
    assert envelope.data["query"] == "bucket('infobox_item').run()"


def test_query_file_path(cli: CliClient, tmp_path: Path) -> None:
    router = Router()
    router.on("action=bucket", bucket_rows(BUCKET_ROW))
    query_file = tmp_path / "query.lua"
    query_file.write_text("bucket('infobox_item').run()", encoding="utf-8")
    result = cli.route_and_run(router, ["bucket", "--query-file", str(query_file), "--json"])
    assert result.exit_code == 0
    (query,) = sent_queries(router)
    assert query == "bucket('infobox_item').run()"


def test_query_file_empty_stdin_exits_2(cli: CliClient) -> None:
    result = cli.route_and_run(Router(), ["bucket", "--query-file", "-"], input=b"   \n")
    assert result.exit_code == 2
    assert "the query is empty" in result.stderr


def test_query_and_query_file_together_exit_2(cli: CliClient) -> None:
    result = cli.route_and_run(
        Router(),
        ["bucket", "--query", "bucket('infobox_item').run()", "--query-file", "-"],
        input=b"ignored",
    )
    assert result.exit_code == 2
    assert "not both" in result.stderr


# -- cache and the request budget -------------------------------------------------


def test_refresh_refetches_and_cache_serves_repeat(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(hit("Raw lobster", pageid=9)))

    first = route_and_run(cli, router, "search", "raw lobster", "--json")
    assert first.exit_code == 0
    assert len(router.requests) == 1
    assert json_envelope(first).meta.cached is False

    second = route_and_run(cli, router, "search", "raw lobster", "--json")
    assert second.exit_code == 0
    assert len(router.requests) == 1
    assert json_envelope(second).meta.cached is True

    third = route_and_run(cli, router, "search", "raw lobster", "--refresh", "--json")
    assert third.exit_code == 0
    assert len(router.requests) == 2
    assert json_envelope(third).meta.cached is False


def test_budget_runs_out_on_third_lookup(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(hit("Raw lobster", pageid=9)))
    for query in ("one", "two"):
        result = route_and_run(cli, router, "search", query, "--max-requests", "2", "--json")
        assert result.exit_code == 0
    third = route_and_run(cli, router, "search", "three", "--max-requests", "2", "--json")
    assert third.exit_code == 4
    assert len(router.requests) == 2
    envelope = json_envelope(third)
    assert envelope.error is not None
    assert envelope.error.code == "budget_exhausted"
    assert envelope.error.retryable is False


# -- cache commands ---------------------------------------------------------------


def test_cache_stats_json_shape(cli: CliClient) -> None:
    result = route_and_run(cli, Router(), "cache", "stats", "--json")
    assert result.exit_code == 0
    envelope = json_envelope(result)
    assert envelope.ok is True
    assert set(envelope.data) == {"cache", "budget"}
    assert set(envelope.data["cache"]) >= {"entries", "hits", "misses", "hit_rate"}
    assert set(envelope.data["budget"]) >= {"used", "limit", "remaining", "window_seconds"}


def test_cache_find_returns_a_key_that_cache_inspect_can_read(cli: CliClient) -> None:
    router = Router()
    router.on("extracts", pages(wiki_page("Raw lobster", extract="A crustacean")))
    fetched = route_and_run(cli, router, "page", "Raw lobster", "--intro")
    assert fetched.exit_code == 0

    result = route_and_run(cli, router, "cache", "find", "lobster", "--limit", "1", "--json")
    assert result.exit_code == 0
    envelope = json_envelope(result)
    entry = envelope.data["entries"][0]
    assert entry["mode"] == "intro" and "body" not in entry
    assert entry["titles"] == ["Raw lobster"]
    assert entry["matched_titles"] == ["Raw lobster"]
    assert envelope.meta.upstream_requests == 0

    inspected = route_and_run(cli, router, "cache", "inspect", entry["key"], "--json")
    assert inspected.exit_code == 0 and "A crustacean" in inspected.stdout

    extracted = route_and_run(
        cli, router, "cache", "inspect", entry["key"], "--title", "raw_lobster", "--json"
    )
    assert extracted.exit_code == 0
    extracted_data = json_envelope(extracted).data
    assert "body" not in extracted_data
    assert extracted_data["page"]["title"] == "Raw lobster"
    assert extracted_data["page"]["extract"] == "A crustacean"

    rendered = route_and_run(
        cli, router, "cache", "inspect", entry["key"], "--title", "Raw lobster"
    )
    assert rendered.exit_code == 0
    assert "Raw lobster" in rendered.stdout and "A crustacean" in rendered.stdout
    assert len(router.requests) == 1


def test_cache_clear_removes_entries_keeps_budget(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(hit("Raw lobster", pageid=9)))

    before = route_and_run(cli, router, "cache", "stats", "--json")
    assert before.exit_code == 0
    assert json_envelope(before).data["cache"]["entries"] == 0
    assert json_envelope(before).data["budget"]["used"] == 0

    lookup = route_and_run(cli, router, "search", "raw lobster")
    assert lookup.exit_code == 0

    after = route_and_run(cli, router, "cache", "stats", "--json")
    assert after.exit_code == 0
    assert json_envelope(after).data["cache"]["entries"] == 1
    assert json_envelope(after).data["budget"]["used"] == 1

    cleared = route_and_run(cli, router, "cache", "clear", "--json")
    assert cleared.exit_code == 0
    assert json_envelope(cleared).data["removed"] == 1

    final = route_and_run(cli, router, "cache", "stats", "--json")
    assert final.exit_code == 0
    assert json_envelope(final).data["cache"]["entries"] == 0
    assert json_envelope(final).data["budget"]["used"] == 1


def test_cache_clear_older_than_keeps_fresh_entry(cli: CliClient) -> None:
    router = Router()
    router.on("list=search", search_result(hit("Raw lobster", pageid=9)))
    lookup = route_and_run(cli, router, "search", "raw lobster")
    assert lookup.exit_code == 0

    result = route_and_run(cli, router, "cache", "clear", "--older-than", "1h", "--json")
    assert result.exit_code == 0
    assert json_envelope(result).data["removed"] == 0

    still_there = route_and_run(cli, router, "cache", "stats", "--json")
    assert json_envelope(still_there).data["cache"]["entries"] == 1


def test_cache_inspect_unknown_key_exits_2(cli: CliClient) -> None:
    result = route_and_run(cli, Router(), "cache", "inspect", "no-such-key")
    assert result.exit_code == 2
    assert "no cache entry named" in result.stderr


# -- help -------------------------------------------------------------------------


# Help output is rich-styled terminal text, and forced-color environments interleave
# escapes inside option names. The contract is the content, so assertions run on the
# plain rendering.
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def test_app_help_names_every_command() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    plain = ANSI.sub("", result.stdout)
    for name in ("prices", "search", "category", "page", "bucket", "cache"):
        assert name in plain


@pytest.mark.parametrize("command", ["prices", "search", "category", "page", "bucket"])
def test_lookup_help_lists_shared_options(command: str) -> None:
    result = CliRunner().invoke(app, [command, "--help"])
    assert result.exit_code == 0
    plain = ANSI.sub("", result.stdout)
    for option in ("--json", "--refresh", "--max-requests"):
        assert option in plain


def test_unknown_command_exits_2() -> None:
    result = CliRunner().invoke(app, ["frobnicate"])
    assert result.exit_code == 2


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_flag_prints_package_version_without_contact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    def build(settings: object):
        raise AssertionError("--version must not build a gateway")

    monkeypatch.setattr("osrs_lookup.cli.Gateway", build)
    env = _blanked_env()
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localappdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg-cache")
    result = CliRunner().invoke(app, [flag], env=env, catch_exceptions=False)
    assert result.exit_code == 0
    assert result.stdout.strip() == f"osrs-lookup {__version__}"


# -- no injection: the tool refuses before any request ----------------------------


def test_subprocess_refuses_without_contact(tmp_path: Path) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("OSRS_LOOKUP_")
    }
    appdata = tmp_path / "subprocess-appdata"
    local = tmp_path / "subprocess-localappdata"
    appdata.mkdir()
    local.mkdir()
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(local)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "subprocess-xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "subprocess-xdg-cache")
    result = subprocess.run(
        [sys.executable, "-c", "from osrs_lookup.cli import app; app()", "search", "x"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode == 2
    assert "no contact is configured" in result.stderr


@pytest.mark.parametrize("io_encoding", ["cp1252", None])
def test_subprocess_writes_non_cp1252_unicode_in_json_and_text_modes(
    tmp_path: Path, io_encoding: str | None
) -> None:
    """Piped stdout/stderr must emit UTF-8 cleanly even when the platform defaults to cp1252."""
    cache_path = tmp_path / "cache.db"
    title = "Unicode test page"
    wikitext = "Word joiner:\u2060 arrow:\u2192 geq:\u2265 diamond:\U0001f4a0"
    key = cache_key("page", True, False, False, title)
    url = str(
        httpx2.URL(
            WIKI_API,
            params=wiki.page_params([title], wikitext=True, intro=False, imageinfo=False),
        )
    )
    cache = Cache(cache_path)
    try:
        cache.put(
            key,
            url,
            pages(wiki_page(title, wikitext=wikitext)),
            fetched_at=10_000_000_000.0,
            ttl_seconds=43_200,
            content_type="application/json",
        )
    finally:
        cache.close()

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("OSRS_LOOKUP_")
    }
    appdata = tmp_path / "subprocess-appdata"
    local = tmp_path / "subprocess-localappdata"
    appdata.mkdir()
    local.mkdir()
    env.update(
        {
            "OSRS_LOOKUP_USER_AGENT": TEST_USER_AGENT,
            "OSRS_LOOKUP_CACHE": str(cache_path),
            "OSRS_LOOKUP_MAX_REQUESTS": "20",
            "APPDATA": str(appdata),
            "LOCALAPPDATA": str(local),
            "XDG_CONFIG_HOME": str(tmp_path / "subprocess-xdg-config"),
            "XDG_CACHE_HOME": str(tmp_path / "subprocess-xdg-cache"),
        }
    )
    if io_encoding is None:
        env.pop("PYTHONIOENCODING", None)
        env.pop("PYTHONUTF8", None)
    else:
        env["PYTHONIOENCODING"] = io_encoding
        env["PYTHONUTF8"] = "0"

    base_cmd = [sys.executable, "-c", "from osrs_lookup.cli import app; app()"]

    json_proc = subprocess.run(
        [*base_cmd, "page", title, "--wikitext", "--json"],
        capture_output=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert json_proc.returncode == 0, json_proc.stderr.decode("utf-8", errors="replace")
    envelope = Envelope.model_validate_json(json_proc.stdout.decode("utf-8").strip())
    assert envelope.data["pages"][0]["wikitext"] == wikitext

    text_proc = subprocess.run(
        [*base_cmd, "page", title, "--wikitext"],
        capture_output=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert text_proc.returncode == 0, text_proc.stderr.decode("utf-8", errors="replace")
    assert wikitext in text_proc.stdout.decode("utf-8")

    inspect_proc = subprocess.run(
        [*base_cmd, "cache", "inspect", key, "--title", title],
        capture_output=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert inspect_proc.returncode == 0, inspect_proc.stderr.decode("utf-8", errors="replace")
    assert wikitext in inspect_proc.stdout.decode("utf-8")
