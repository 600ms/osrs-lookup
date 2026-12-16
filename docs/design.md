# Design

## Purpose

`osrs-lookup` is a local data gateway for Old School RuneScape (OSRS). It gives AI agents, and the code they write, accurate data from the wiki's structured APIs, and it makes the polite way of asking the only way the tool offers.

Prompt instructions about rate limits are easy to forget and easy to bypass. So the rules live in code at the tool boundary: one HTTP client, one cache, one limiter and one budget that every caller shares.

## Goals

1. **Structured lookups only.** Prices, page text and structured tables come from the prices API, the MediaWiki API and the Bucket query API. The tool never fetches wiki HTML and never drives a browser.
2. **Etiquette in code.** A required contact `User-Agent`, a persistent cache, serialized requests, a request budget with backoff, and a strict list of allowed hosts. No caller can switch any of these off.
3. **Nothing runs until it is called.** The CLI runs when invoked. The MCP server runs when a host starts it.
4. **Publishable from the first commit.** Contact details, local paths and personal details are configuration. The JSON results, the exit codes and the MCP tool definitions are the product.
5. **Prove it, do not claim it.** Every rule below has an automated test.

## Non-goals

- A hosted proxy or service. Everything runs on the caller's machine.
- Client libraries in other languages.
- Rebuilding structured tables from wikitext.
- Accounts, sign-in, telemetry or dashboards.
- Editing the wiki, RuneScape 3 content or real-time price streaming.

## Architecture

```
CLI (cli.py) ----\
                 +--> service.py --> sources/ --> UpstreamClient (http.py) --> allowed hosts
MCP (server.py) /          |                        |
                           +--> cache.py (SQLite) <-- etiquette.py (limiter, budget)
```

- **One service layer, two transports.** The CLI and the MCP tools call the same functions and return the same result envelope.
- **One client.** `UpstreamClient` is the only code that contacts an upstream. It talks to three hosts and refuses any other.
- **Shared state in the cache database.** The rate limiter and the request budget are rows in the SQLite cache, guarded by an immediate transaction. CLI processes that start and exit, and a long-running MCP server, therefore share one limiter and one budget.

## Etiquette contract

| Rule | Behaviour |
| --- | --- |
| Contact | No upstream request without a contact `User-Agent`. Missing, empty, placeholder and default-library values are refused with exit code 2 |
| Allowed hosts | `oldschool.runescape.wiki`, `prices.runescape.wiki`, `api.weirdgloop.org` |
| Headers | The contact `User-Agent` and `Accept-Encoding: gzip` on every request |
| MediaWiki lag | `maxlag=5` on every `api.php` request |
| Spacing | At least 1 second between upstream requests, across all processes on the machine. The floor is 0.5 seconds |
| Budget | At most 20 uncached upstream requests in any rolling 15 minute window, by default. Retries count |
| Backoff | On 429 and 503, wait as `Retry-After` asks, up to three retries. Then stop with a terminal `rate_limited` error |
| Recovery | A spent budget reports when the oldest counted request ages out, if known. The slot is not reserved. Cached answers keep being served |
| Cache admin | `cache clear` removes cached content only. The limiter and budget state cannot be reset by any tool |

A human at a terminal can raise the budget for one run with `--max-requests`. No MCP tool argument can.

## Commands and tools

| CLI command | MCP tool | Upstream source | Cache lifetime |
| --- | --- | --- | --- |
| `prices <endpoint>` | `osrs_prices` | Prices API: `mapping`, `latest`, `5m`, `1h` | 24 h, 2 min, 5 min, 30 min |
| `search <query>` | `osrs_search` | MediaWiki `list=search` | 6 h |
| `category <name>` | `osrs_category` | MediaWiki `list=categorymembers` | 6 h |
| `page <title...>` | `osrs_page` | MediaWiki `action=query`, titles batched | 12 h |
| `bucket ...` | `osrs_bucket` | Bucket query API (best effort) | 12 h, or 24 h for the table inventory |
| `cache stats` | `osrs_cache_stats` | none | |
| `cache inspect <key> [--title <title>]` | `osrs_cache_inspect` | none | |
| `cache find <title>` | `osrs_cache_find` | none | |
| `cache clear` | not registered | none | |

- **`page`** accepts several titles and batches them, so callers never need to loop over titles one request at a time. Each fetched page is unpacked and cached individually by canonical title and read mode (with alias pointers for normalized or redirected titles), so later single-title or overlapping batch lookups in the same mode hit the cache. Options select extracts, wikitext, revision identifiers, a section list, one section, or image metadata. A page whose plain-text extract is empty (template-wrapped pages) carries a hint pointing at `--wikitext` and `--sections`.
- **`bucket`** takes a raw query or structured flags (`--from`, `--select`, `--where`, `--join`, `--order-by`, `--limit`, `--offset`), or a query read from a file or standard input with `--query-file -`. `--select`, `--where` and `--join` can be repeated. `--list` returns the table inventory and `--describe <table>` returns a table's fields.
- **Structured flags are compiled, not passed through.** Only lowercase table and field names are accepted. A condition value that is a bare number is sent as a number. Every other value becomes an escaped string literal, so input cannot end the literal early.
- **Check field names first.** A table's fields are not guessable. For example, the item table is `infobox_item` and names an item in `item_name`.
- **Bucket is best effort.** Its API is unstable upstream. When a Bucket lookup fails and the query names a single wiki page, the tool returns the page itself marked `degraded: true`. When the query selects many rows, it returns a structured `bucket_unavailable` error (exit code 6).
- **Item identifiers.** The prices mapping covers tradeable items only. The identifier of an untradeable item comes from a Bucket table or from the wikitext of its page. When both ID and name filters are set, all price endpoints select items matching either. A name the mapping does not know returns `unresolved_names` and cheap `name_suggestions` from the mapping already fetched.
- **`--refresh`** fetches again once, whatever the cache says. It is still rate limited and counted against the budget.

## Result envelope

Every command returns one JSON object, in `--json` output and in MCP `structured_content`:

```json
{
  "schema_version": 1,
  "ok": true,
  "data": {},
  "error": null,
  "meta": {
    "cached": false,
    "fetched_at": "2026-01-01T00:00:00Z",
    "upstream_requests": 1,
    "stale": false,
    "degraded": false
  }
}
```

| Field | Meaning |
| --- | --- |
| `ok` | `true` when the lookup succeeded |
| `data` | The answer, or `null` on an error |
| `error` | `null`, or an object with `code`, `message`, `retryable`, `recovery` and, for a spent budget, `reset_at` |
| `meta.cached` | The answer came from the cache. This does not mean the call was free: `meta.upstream_requests` says what it cost |
| `meta.upstream_requests` | Upstream requests made for this call, including a failed attempt that was followed by a fallback |
| `meta.stale` | The upstream failed and an expired cached answer was served |
| `meta.degraded` | The structured source failed and a fallback answer was served |

`error.retryable` is `false` for `rate_limited` and `budget_exhausted`. When present, `error.reset_at` marks the next expiry in the shared rolling budget, not a full reset or guaranteed capacity. `cache stats` reports the same expiry in `budget.window_reset_at`.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `2` | Usage or configuration error |
| `3` | Rate limited by the upstream. Do not retry |
| `4` | Request budget exhausted. Stop fresh lookups for now |
| `5` | Upstream error |
| `6` | Structured table lookup unavailable |

## Cache

- One SQLite file per operating system, in write-ahead log mode.
- Each source has a cache lifetime suited to how often it changes (see the command table).
- An expired entry that carries a validator is revalidated with one conditional request, which costs far less than a full fetch.
- When the upstream fails or the budget is spent and an expired entry exists, the expired answer is served and marked `stale: true`.
- An answer the upstream delivered with an error inside it is never stored, so a failed lookup is retried on the next call.
- Each entry records the full request URL, so `cache inspect` shows which request produced it.
- `cache find <title>` searches locally cached page responses by requested, aliased or resolved title, ignoring case and treating underscores as spaces. It returns matching keys, all titles stored in each entry (`titles`), the matching titles (`matched_titles`), read modes, fetch times and freshness in newest-first order. It returns at most ten entries by default (up to fifty with `--limit`). Use `cache inspect <key>` for the raw cached entry, or `cache inspect <key> --title <title>` to extract one normalized page record (including from older multi-page batch entries). A matching cached response can still contain a redirect or a missing page.

## MCP contract

- The server runs over stdio (`osrs-lookup mcp`). A Streamable HTTP mode exists in code (`osrs-lookup serve`) for hosts that need it.
- Each tool returns the result envelope in `structuredContent` and a readable summary in `content`. A failed call returns the failure envelope in `structuredContent` with `isError` set to `true`, so a caller can read `retryable` and `recovery` the same way for every tool.
- Every tool declares one `outputSchema`, the schema of the result envelope.
- Every tool declares that it is read-only, non-destructive, and idempotent. `osrs_cache_find` declares that it only operates locally.
- Tools are registered in a fixed order: `osrs_bucket`, `osrs_page`, `osrs_search`, `osrs_category`, `osrs_prices`, `osrs_cache_stats`, `osrs_cache_inspect`, `osrs_cache_find`.
- `osrs_prices` accepts one `id` or `name` as a plain value or a list, and refuses a call with no filter unless `include_all` is set.
- `cache clear` is not an MCP tool. An autonomous agent has no reason to clear a cache.
- The server exits at startup if no contact is configured.
- Results carry no cache lifetime. The installed SDK cannot attach one to a tool result. The `meta.fetched_at` field and the cache lifetimes in the command table say how fresh an answer is.
- The server has no way to hand its skill to a host. The installed SDK version does not support that, so the skill is placed as a plain file.

## Skill

`skills/osrs-wiki-lookup/SKILL.md` is the companion skill. It is plain Markdown and contains no personal details. It teaches a four-step lookup order:

1. Local sources: the cache, local data and repository documentation.
2. Structured APIs through this tool: prices, structured tables, then page text.
3. Web search, used only to find an exact page title.
4. Never fetch wiki HTML or automate a browser against the wiki.

The skill's version equals the package version. The tool prints the canonical text (`osrs-lookup skill`) and checks a placed copy (`osrs-lookup skill --check <path>`) without writing to any path. Neither command needs a contact or the cache.

The repository keeps one copy of the skill file. The build maps that copy into the package, so an install from a built wheel prints and checks the skill exactly like an install made from a checkout.

## Proofs

Each rule has a test in `tests/`. Tests inject a mock transport, so they never contact an upstream.

| Proof | Test |
| --- | --- |
| Every request carries the contact `User-Agent`, gzip and `maxlag` | `tests/test_http.py` |
| Refused contact values cause exit code 2 and no network activity | `tests/test_config.py` |
| Environment overrides the user config, which overrides failing closed | `tests/test_config.py` |
| The same lookup twice makes one upstream request, then none | `tests/test_service.py` |
| Concurrent processes space requests at least one second apart | `tests/test_etiquette.py` |
| A third uncached request over a budget of two trips with a reset time; cached reads continue; the window later admits traffic | `tests/test_etiquette.py` |
| `cache clear` leaves limiter and budget rows untouched | `tests/test_cache.py`, `tests/test_cli.py` |
| A single-page Bucket failure falls back to the page and reports what it cost; a multi-row failure returns `bucket_unavailable` without opening a page | `tests/test_bucket.py` |
| Bucket input cannot break out of a string literal, and only a plain name is accepted | `tests/test_bucket.py` |
| Forty-five titles are fetched in three batched requests, and batched pages hit individually on later reads | `tests/test_lookups.py` |
| Each source is refetched after its own cache lifetime and not before | `tests/test_lookups.py` |
| An id-only price lookup does not also fetch the item mapping | `tests/test_lookups.py` |
| Each exit code is returned for the condition that causes it | `tests/test_cli.py` |
| The command line refuses to run without a contact, in a real process, and writes UTF-8 cleanly even on non-UTF-8 standard streams | `tests/test_cli.py` |
| Every MCP result validates against its declared schema | `tests/test_server.py` |
| The server registers its tools in a fixed order, with read-only and non-destructive annotations | `tests/test_server.py` |
| A failed tool call returns the failure envelope, with terminal errors marked not retryable | `tests/test_server.py` |
| The MCP server refuses to start without a contact, over real stdio | `tests/test_server.py` |
| Tracked files carry no contact address or personal path | `tests/test_repo_hygiene.py` |
| Commit messages carry no contact address, personal path or machine name | `tests/test_repo_hygiene.py` |
| A wheel install, with no checkout to read, prints and checks the skill at the package version | `tests/test_skill.py` |

## Later, not now

- Published packages on a package index.
- Adapters for other OSRS data sources.
