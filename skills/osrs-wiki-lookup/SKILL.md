---
name: osrs-wiki-lookup
description: "Look up Old School RuneScape (OSRS) data through the osrs-lookup CLI or its MCP tools: Grand Exchange prices, wiki page text, page titles and structured wiki tables. Use for any OSRS lookup instead of web search or fetching wiki pages directly."
metadata:
  version: "0.1.2"
  source: "https://github.com/600ms/osrs-lookup"
---

Requires: osrs-lookup >= 0.1.2

# OSRS lookup

Use `osrs-lookup` for OSRS facts: item prices, item stats, drop rates, requirements, monsters and mechanics. It reads structured APIs, caches answers and rate-limits itself. Do not fetch wiki HTML, and do not automate a browser against the wiki.

## Lookup order

1. **Local sources first.** Use data already in the task, in the repository or in the local cache. `osrs-lookup cache stats` shows cache and budget totals. Find an earlier page response by title with `osrs-lookup cache find "Dragon claws" --json` or `osrs_cache_find(title="Dragon claws")`. Each find match lists all titles stored in that entry (`titles`) alongside `matched_titles`, the read mode and freshness. Pass `--title "<Title>"` to `osrs-lookup cache inspect <key> --title "Dragon claws"` (or `title` to `osrs_cache_inspect`) to extract one normalized page record instead of raw API JSON, including from older multi-page cache entries. Treat expired entries as historical.
2. **Structured APIs through this tool.** Prices from `prices`. Facts from structured tables with `bucket`. Prose from `page`. Find exact titles with `search` or `category`.
3. **Web search, for titles only.** Use general web search to find the exact name of a wiki page. Treat search snippets as pointers, never as the source of a number.
4. **Never scrape.** Do not fetch `*.runescape.wiki` HTML or render it in a browser. That bypasses the cache and the rate limits.

## Basics

- Add `--json` to any command for a stable JSON envelope. Fields `ok`, `error` and `meta` tell you whether the call worked and whether the answer came from the cache. Omit `--json` when you only want readable tables or unescaped page text and wikitext on stdout (cache and request notes go to stderr).
- The tool sends no request until a contact address is configured. Exit code `2` means a usage or configuration problem, including a missing contact.
- Exit codes `3` (rate limited) and `4` (budget spent) are final for now. Read `error.recovery` and wait. Do not retry in a loop and do not try another route to the same data.
- A fresh cache hit costs no upstream request. Batched `page` lookups unpack and cache each page individually by canonical title and read mode, so later single-title or overlapping batch lookups in the same mode hit the cache. A different read mode (such as `--intro` versus `--wikitext`) caches separately. Pass `--refresh` only when you know the data changed, for example on the day of a game update.

## Prices

```bash
osrs-lookup prices latest --name "Dragon claws" --json
osrs-lookup prices 5m --id 4151 --json
osrs-lookup prices mapping --name "Abyssal whip" --json
```

Endpoints are `mapping`, `latest`, `5m` and `1h`. Field names differ between endpoints. For example, `5m` returns `avgHighPrice` and `avgLowPrice`, while `latest` uses other names, so read the keys the result returns instead of assuming them. The mapping covers tradeable items only. For an untradeable item, take its item ID from a `bucket` table (`item_id`) or from the wikitext of its page, then use that ID with `page` or `bucket`.

When both ID and name filters are present, all endpoints return items matching either filter.

A name the mapping does not know returns `unresolved_names` with `name_suggestions` picked from the mapping at no extra cost. Charged and degradable items often map under a suffix, such as `Obligator (uncharged)`.

## Page text

```bash
osrs-lookup search "raw lobster" --json
osrs-lookup page "Raw lobster" --json
osrs-lookup page "Raw lobster" "Lobster pot" --intro --json
osrs-lookup page "Raw lobster" "Lobster pot" --wikitext --json
osrs-lookup page "Dragon claws" --sections --json
osrs-lookup page "Dragon claws" --section 2 --json
```

Batch known titles and use `--intro` (`intro=true` in MCP) when the opening text is enough. Search for uncertain titles rather than guessing subpages. Before relying on a batch result, check `title`, `requested_as` and `missing` so that a redirect or miss is not mistaken for the requested article.

Use `--sections` to list headings and `--section <number>` for one section. That reduces output, but listing then fetching costs two requests on a cold cache. Template-wrapped pages such as news posts (`Update:*`) can have an empty plain-text extract. Prefer `--wikitext` for those when you need the full content. An empty extract may carry a `hint`.

## Images, icons and sprites

The tool finds an image and describes it. It does not download the file.

1. Find the wiki file for the item with a structured table query. The `image` field of `infobox_item` holds a file title such as `File:Raw lobster.png`.
2. Read that file page with image info. The result holds the image URL, its size in pixels, its MIME type and a SHA-1 hash.

```bash
osrs-lookup bucket --from infobox_item --select item_name,image --where item_name="Raw lobster" --json
osrs-lookup page "File:Raw lobster.png" --imageinfo --json
```

`--imageinfo` returns data only for a `File:` page, not for the page of the item itself. Use the URL from the result where an image is needed, for example in an image tag.

## Structured tables

Prefer `bucket` over `page --wikitext` for structured game data such as item metadata, equipment bonuses, monster stats, drop tables and spells. Pulling a structured table avoids parsing large wikitext dumps.

```bash
osrs-lookup bucket --list --json
osrs-lookup bucket --describe infobox_bonuses --json
osrs-lookup bucket --from infobox_item --select item_id,item_name,examine --where item_name="Raw lobster" --json
osrs-lookup bucket --query "bucket('infobox_item').select('item_id','image','examine').where('item_name','Raw lobster').run()" --json
```

High-leverage tables (run `--describe <table>` first to confirm exact field names):

- `infobox_item`: item IDs, names, examine text, images, value and tradeable flags
- `infobox_bonuses`: equipment attack, defence and other bonuses, equipment slot and attack speed
- `infobox_monster`: combat level, hitpoints, combat stats, weaknesses and slayer data
- `dropsline`: monster drop tables, quantities and rarity
- `infobox_spell`: spellbook, level requirement, runes and max hit

- Check table and field names with `--list` and `--describe` before writing a query. Guessing names wastes requests. Run `--list` to discover other tables (such as quests, shops or combat achievements).
- `--select`, `--where` and `--join` can be repeated. A condition value that is a bare number is compared as a number; any other value is compared as text.
- Prefer the structured flags. For a query the flags cannot express, pass raw Lua with `--query`, or read it from standard input with `--query-file -`. Reading from a file avoids shell quoting problems with nested quotes.
- The table API is best effort. When it fails for a single page, the answer is the raw page marked `degraded: true`. When it fails for a query that selects many rows, the result is exit code `6` (`bucket_unavailable`).

## MCP tools

When a host is configured to launch `osrs-lookup mcp`, the same lookups appear as tools: `osrs_bucket`, `osrs_page`, `osrs_search`, `osrs_category`, `osrs_prices`, `osrs_cache_stats`, `osrs_cache_inspect` and `osrs_cache_find`. The rules above apply to them too. Each tool takes the same arguments as its command, without the leading dashes, and returns the same JSON envelope. A single `id` or `name` can be a plain value instead of a list, and `osrs_prices` refuses a call with no filter: pass at least one `id` or `name`, or `include_all=true` when every item is really wanted. `osrs_cache_inspect` accepts an optional `title` argument to extract one normalized page record from a cached page entry. A failed call returns the envelope with `ok` set to `false`; read `error.recovery` and `error.retryable` from it as you would from the command line. `osrs_bucket` takes the text of a raw query in its `query` argument, because a tool cannot read standard input.

## Categories

```bash
osrs-lookup category "2026 updates" --json
```

## When a lookup fails

- Exit `4`: the rolling request budget is spent. `error.reset_at`, when present, is when the oldest counted request ages out, not a full reset or a reservation. Use cached answers and coordinate fresh lookups with any agents sharing the budget instead of retrying independently.
- Exit `3`: the upstream asked for a pause. Wait as `error.recovery` says.
- Exit `5`: the upstream failed and no cached answer was returned. If a successful response has `meta.stale` set to `true`, an expired cached answer was returned; say so when you use it.
