# Configuration

`osrs-lookup` reads its settings from environment variables first and from an OS-local user config file second. Nothing has to be set in a repository, and nothing personal belongs in one.

## Contact (required)

The tool refuses to make an upstream request until a contact address is configured, and exits with code 2 instead. Configure one of:

- `OSRS_LOOKUP_CONTACT` (environment variable), or
- `contact` in the user config file.

The full `User-Agent` is assembled from the package version, the project URL and the contact:

```
osrs-lookup/<version> (<project-url>; Contact: <contact>[; caller: <tag>])
```

An optional caller tag (`OSRS_LOOKUP_CALLER_TAG`, or `caller_tag` in the config file) is appended when a downstream tool wants to identify itself.

`OSRS_LOOKUP_USER_AGENT` replaces the whole string. Use it when a caller must control the exact header.

A configured `User-Agent` is refused, with exit code 2 and no network activity, when it is empty, when it still contains the `<contact>` placeholder, or when it matches a default library string such as `python-requests`, `httpx` or `curl`.

## Precedence

1. Environment variables.
2. The user config file.
3. Fail closed (exit code 2).

Environment variables always win. This lets a caller override a setting for one run without editing the config file.

## User config file

| Operating system | Path |
| --- | --- |
| Windows | `%APPDATA%\osrs-lookup\config.toml` |
| Linux (and other POSIX systems) | `~/.config/osrs-lookup/config.toml` |

On POSIX systems the standard `XDG_CONFIG_HOME` setting is honoured. The file is plain TOML:

```toml
contact = "you@example.com"
caller_tag = "my-bot"
# api_token = "..."   # reserved for an upstream that later requires one
```

| Key | Meaning |
| --- | --- |
| `contact` | Contact address for the `User-Agent` |
| `caller_tag` | Optional caller identifier appended to the `User-Agent` |
| `api_token` | Optional bearer token sent as `Authorization` when an upstream requires one |

## Environment variables

| Variable | Meaning |
| --- | --- |
| `OSRS_LOOKUP_CONTACT` | Contact address |
| `OSRS_LOOKUP_CALLER_TAG` | Optional caller identifier |
| `OSRS_LOOKUP_USER_AGENT` | Replaces the assembled `User-Agent` |
| `OSRS_LOOKUP_API_TOKEN` | Optional bearer token for the auth seam |
| `OSRS_LOOKUP_CACHE` | Path to the cache database file |
| `OSRS_LOOKUP_MAX_REQUESTS` | Uncached upstream requests allowed per budget window (default `20`) |
| `OSRS_LOOKUP_WINDOW_MINUTES` | Length of the budget window (default `15`) |
| `OSRS_LOOKUP_SESSION` | Partitions the budget so one caller's spend does not count against another's |
| `OSRS_LOOKUP_MIN_INTERVAL` | Minimum seconds between upstream requests (default `1.0`; values below `0.5` are raised to `0.5`) |

## Cache location

| Operating system | Default path |
| --- | --- |
| Windows | `%LOCALAPPDATA%\osrs-lookup\cache.db` |
| Linux (and other POSIX systems) | `~/.cache/osrs-lookup/cache.db` |

`OSRS_LOOKUP_CACHE` overrides it. On POSIX systems the standard `XDG_CACHE_HOME` setting is honoured.

The cache file holds cached content and the limiter and budget state. Do not place it on a network share or on a mount shared between two operating systems: SQLite in WAL mode relies on local file locking.

## Budget overrides

The request budget limits uncached upstream requests. Two overrides exist for a person at a terminal:

- the `--max-requests` option on any lookup command
- `OSRS_LOOKUP_MAX_REQUESTS`

Neither is exposed as an MCP tool argument, so an autonomous agent cannot raise its own budget.
