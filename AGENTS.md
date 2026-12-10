# osrs-lookup

Python 3.11+ (`uv`-managed) CLI (`osrs-lookup`) and stdio MCP server that returns OSRS wiki and Grand Exchange data from structured APIs, behind a cache and an etiquette layer that cannot be bypassed.

## Commands

All commands run via `uv run`:

```bash
uv sync                                        # install/sync deps (incl. dev)
uv run osrs-lookup --help                      # command list
uv run osrs-lookup prices latest --id 4151 --json
uv run osrs-lookup search "raw lobster" --json
uv run osrs-lookup page "Raw lobster" --json
uv run osrs-lookup bucket --list --json
uv run osrs-lookup cache stats                 # hit rate, upstream request totals, budget
uv run pytest                                   # full suite (testpaths=tests)
uv run ruff check .                            # lint (line-length 100)
uv run ruff format .                            # format
uv run pre-commit run --all-files              # ruff + pytest (enforced on commit)
```

A lookup makes no network request until a contact is configured (`OSRS_LOOKUP_CONTACT` or the OS-local user config file); it exits with code 2. Tests never need one: they inject a mock transport.

## Architecture

- **Two transports, one service layer:** `cli.py` (typer) and `server.py` (MCP) both call the functions in `service.py`. Every result is the pydantic envelope from `models.py`, so `--json` and MCP `structured_content` carry the same contract.
- **One client:** `http.py` (`UpstreamClient`) is the only code that opens an upstream connection. It enforces the domain allowlist, the `User-Agent`, gzip, `maxlag`, and 429/503 backoff. The `transport` argument is the seam for tests.
- **Etiquette state lives in the cache DB:** `etiquette.py` (`Gate`) holds the cross-process rate limiter and the rolling-window budget in SQLite, so one-shot CLI processes and a long-running MCP server share both. `cache.py` owns the schema and keeps `content` rows apart from limiter and budget rows.
- **Sources:** `sources/prices.py`, `sources/mediawiki.py`, `sources/bucket.py` build requests and parse responses. They receive a client and never construct URLs for hosts outside the allowlist.
- **Fetch pipeline:** `service.fetch()` checks the cache, asks the gate to admit the request, performs a conditional GET when the entry is expired, and stores the result. A cache hit never touches the limiter or budget.
- **Skill:** `skill.py` reads `skills/osrs-wiki-lookup/SKILL.md`. The tool only prints it or checks a placed copy; it never writes to a skill directory.

## Guardrails

- **Never add a second path to the network.** New lookups go through `UpstreamClient`. No scraping, no HTML parsing, no browser automation, no generic URL fetcher.
- **Contact stays in configuration.** Never add a default contact or a default `User-Agent` to the package, and never commit a contact value, a personal path or a tooling-harness name. `tests/test_repo_hygiene.py` enforces this.
- **Cache admin is content-only.** `cache clear` deletes `content` rows only. No code path that an agent can reach may reset the limiter or the budget.
- **Terminal errors stay terminal.** `rate_limited` and `budget_exhausted` report a recovery condition and never look retryable.
- **Keep the core synchronous.** The client and the store are sync; MCP handlers are plain sync functions.
- **Update the skill with the CLI.** When a flag or exit code changes, change `skills/osrs-wiki-lookup/SKILL.md` and `docs/design.md` in the same commit. The skill's `metadata.version` must equal the package version.

## On-Demand References

- `docs/design.md` - architecture, etiquette contract, command surface, envelope and exit codes, proofs
- `docs/configuration.md` - settings, user config file, cache location, precedence
- `skills/osrs-wiki-lookup/SKILL.md` - how agents should call the tool
