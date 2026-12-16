# osrs-lookup

A local lookup gateway for Old School RuneScape (OSRS) data. It answers questions about Grand Exchange prices, wiki page text and structured wiki tables through the wiki's structured APIs, and it enforces good manners toward those APIs in code rather than in prompts.

Every lookup goes through one client that sends an honest contact `User-Agent`, serves answers from a persistent cache, spaces requests at least a second apart across every process on the machine, and stops after a fixed number of uncached requests per rolling window. An agent cannot skip any of these steps, and the cache and the request history can be inspected at any time.

## Why

Agents and the scripts they write often fetch wiki pages repeatedly, in parallel, with no caching and with a library's default `User-Agent`. That puts avoidable load on a community-run wiki. Prompt instructions alone do not prevent it. A tool boundary does.

## Quick start

### 1. Install

Install the release with [`uv`](https://docs.astral.sh/uv/), pinned to a tag:

```bash
uv tool install git+https://github.com/600ms/osrs-lookup@v0.1.2
```

This installs the `osrs-lookup` command. `uv` provisions a suitable Python (3.11 or newer) when none is present. Pin a tag: an unpinned Git install follows the default branch. For work on the code itself, use the [checkout's project environment](#development) without replacing the installed release.

Already installed? See [Upgrading osrs-lookup](docs/upgrading.md) to move to a
new release and refresh your agent's skill and MCP connection.

### 2. Set a contact, then connect the MCP server

The tool refuses to contact the wiki until a contact address is configured. Set the `OSRS_LOOKUP_CONTACT` environment variable, or the `contact` key in the user config file ([docs/configuration.md](docs/configuration.md) gives the file location for each operating system and every setting). Then register the stdio server with your host. A common configuration shape:

```json
{
  "mcpServers": {
    "osrs-lookup": {
      "command": "osrs-lookup",
      "args": ["mcp"],
      "env": { "OSRS_LOOKUP_CONTACT": "you@example.com" }
    }
  }
}
```

If the file that holds this snippet is committed to a repository, leave the `env` block out
and set `contact` in the user config file instead, so no address is committed.

The server exits at startup when no contact is configured.

### 3. Install the companion skill (optional)

A skill is a small Markdown file that tells an agent when and how to use this tool.
Installing it means placing that file where your host or agent loads skills from; the
installers below do that placement for you:

```bash
gh skill install 600ms/osrs-lookup osrs-wiki-lookup   # GitHub CLI
npx skills add 600ms/osrs-lookup                      # skills CLI
openclaw skills install <checkout>/skills/osrs-wiki-lookup   # openclaw skills
```

The `openclaw skills` line installs the skill directory from a checkout of this
repository. Its `git:` form expects `SKILL.md` at the repository root, which this
layout does not use. Add `--agent <id>` on a host configured with more than one
agent, and use the manual placement below where an install policy blocks local
paths.

Or place it yourself. Replace `<skills-directory>` with the skills location your host
documents, keeping the `osrs-wiki-lookup/SKILL.md` name:

```bash
mkdir -p <skills-directory>/osrs-wiki-lookup
osrs-lookup skill > <skills-directory>/osrs-wiki-lookup/SKILL.md
osrs-lookup skill --check <skills-directory>/osrs-wiki-lookup/SKILL.md
```

`osrs-lookup skill --check` compares the placed copy with the text this install carries
and reports any difference or version drift; it never writes to the path.

The MCP server gives an agent the lookup tools; the skill teaches it when to reach for them and how to use them politely. The tools work without the skill, and the skill is what keeps a first session inside one request budget.

## Commands

| Command | Returns |
| --- | --- |
| `osrs-lookup prices <endpoint>` | Grand Exchange data: `mapping`, `latest`, `5m`, `1h` |
| `osrs-lookup search <query>` | Wiki page titles matching a search |
| `osrs-lookup category <name>` | Pages in a wiki category |
| `osrs-lookup page <title...>` | Page extracts, wikitext, sections or image metadata, fetched in batches |
| `osrs-lookup bucket ...` | Structured wiki tables, through a query or structured flags |
| `osrs-lookup cache stats` | Hit rate, entry counts, upstream request totals, budget remaining |
| `osrs-lookup cache find <title>` | Find cached page responses by title without contacting the wiki |
| `osrs-lookup cache inspect <key> [--title <title>]` | One cache entry, or one normalized page record when `--title` is set |
| `osrs-lookup cache clear` | Removes cached content (never the limiter or budget state) |
| `osrs-lookup skill` | Prints the companion skill text |
| `osrs-lookup skill --check <path>` | Compares a placed skill copy with the canonical text |
| `osrs-lookup --version` | Prints the installed package version (`-V` is the short form) |

Every command accepts `--json` for a stable JSON result and prints readable text otherwise. Run `osrs-lookup <command> --help` for all options.

## Results and exit codes

`--json` output is one envelope with the same shape for every command, including errors: `schema_version`, `ok`, `data`, `error` and `meta`. [docs/design.md](docs/design.md) defines it.

| Exit code | Meaning |
| --- | --- |
| `0` | Success |
| `2` | Usage or configuration error, including a missing or invalid contact |
| `3` | Rate limited by the upstream. Terminal: do not retry |
| `4` | Request budget exhausted. Stop fresh lookups for now |
| `5` | Upstream error |
| `6` | Structured table lookup unavailable |

## Cache and request budget

Answers are cached in a SQLite file per operating system, with a lifetime suited to each data source. A fresh cache hit costs no upstream request. By default, the gateway allows 20 upstream requests per rolling 15 minute window. When the budget is spent, the reported time tells you when the oldest counted request ages out. It does not reset the whole budget or reserve a slot for you. Cached answers remain available.

Use `osrs-lookup cache stats` to see the budget and `osrs-lookup cache find "Abyssal whip"` to find cached page responses by title. Batched `page` lookups cache each page individually by canonical title and read mode, so later single-title or overlapping batch reads hit the cache. Pass a matching key to `osrs-lookup cache inspect <key> --title "Abyssal whip"` to read a normalized page record cleanly, or omit `--title` for the raw cached entry. Neither command contacts the wiki.

## MCP server

The same lookups are available as MCP tools over stdio, launched by the command `osrs-lookup mcp` (the JSON snippet in Quick start registers it). Each tool returns the result envelope in `structuredContent` and a readable summary in `content`, and declares itself read-only. `cache clear` is deliberately not an MCP tool. The server exits at startup if no contact is configured.

## Skill

The companion skill [`skills/osrs-wiki-lookup/SKILL.md`](skills/osrs-wiki-lookup/SKILL.md) teaches agents when and how to call the tool. It is plain Markdown. Quick start lists the installers; `osrs-lookup skill` prints the canonical text and `osrs-lookup skill --check <path>` compares a placed copy without writing to it. The built package carries the skill, so both commands work from any install.

## Documentation

| Document | Contents |
| --- | --- |
| [docs/design.md](docs/design.md) | Architecture, the etiquette contract, commands, results and tests |
| [docs/configuration.md](docs/configuration.md) | Contact, settings, cache location and precedence |
| [docs/upgrading.md](docs/upgrading.md) | Updating the installed command, companion skill and MCP server |
| [docs/blessed-client.md](docs/blessed-client.md) | Using the lookups from your own scripts and bots |
| [docs/etiquette.md](docs/etiquette.md) | API etiquette, standalone for other tool authors |

## Development

```bash
uv sync --locked               # install into the checkout's environment
uv run osrs-lookup --help      # run the checkout's command
uv run pytest                  # test suite
uv run ruff check .            # lint
uv run ruff format .           # format
uv run pre-commit run --all-files
```

Use `uv tool install -e .` only if you want the live checkout on PATH in place
of the pinned release. To switch back, [install the release tag again](docs/upgrading.md#1-update-the-command).

## Publishing a release

After the version bump is merged, open **Actions → Publish release → Run workflow**,
select `main`, and enter the matching tag (for example `v0.1.2`). The workflow tests
that commit, builds the wheel and source archive, then tags the commit and publishes
both archives on GitHub. Merging a pull request does not publish a release.

If publishing stops partway through, check for an existing draft release before
rerunning. The workflow will not move an existing tag to a different commit.

## License

MIT-0 (no attribution required). See [LICENSE](LICENSE).
