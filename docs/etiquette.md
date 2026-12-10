# Etiquette for OSRS data clients

Anyone writing a bot, script, plugin, spreadsheet integration, or agent tool that reads Old School RuneScape wiki or Grand Exchange data is talking to community-run infrastructure. This reference is standalone and can be copied into your own project conventions. It states the rules `osrs-lookup` enforces in code.

## Why

The wiki is run by volunteers, and unmitigated scraping is expensive. Crawlers that spoof browsers, rotate addresses, and fetch uncached deep links have cost the operators multiples of all human traffic combined (their director described the situation in March 2026: https://weirdgloop.org/blog/clankers). The rules below are what the operators ask of API clients.

## The rules

1. **Use the structured APIs.** Prices come from `prices.runescape.wiki/api/v1/osrs/*`, structured tables from the Bucket API (`action=bucket` on `oldschool.runescape.wiki/api.php`), and page text from the MediaWiki Action API (`api.php`). Never scrape wiki HTML and never drive a browser against the wiki. The APIs are the interface the operators sanction and tune; HTML scraping walks around every control they have.
2. **Identify yourself.** Send a `User-Agent` with your tool name, its version, and a contact that reaches a human: `MyTool/1.2 (Contact: you@example.com)`. Never send a default library header and never impersonate a browser. Maintainers need to reach someone when a client misbehaves.
3. **Cache persistently.** Store answers on disk with a lifetime per source: daily for item mappings, minutes for current prices, many hours for page text. Revalidate cheaply with `ETag` / `If-Modified-Since` or batched revision checks instead of refetching pages. Most answers do not change between two of your calls.
4. **Batch and serialize.** Fetch many titles in one request (`titles=A|B|C`) and send requests one at a time, at most about one per second. Parallel fan-out multiplies load without getting answers sooner.
5. **Compress and warn.** Send `Accept-Encoding: gzip`, and `maxlag=5` on every `api.php` request. Both are free, and the lag parameter keeps you out of the way while the wiki is busy.
6. **Honor backpressure.** On `429` or `503`, do what `Retry-After` says and back off exponentially. After a few attempts, stop and report "rate limited, do not retry" with the recovery condition. A tight retry loop turns a limit into an outage.
7. **Cap your own run.** Give each run a budget of uncached requests (a few dozen is plenty for one task) and stop when it is spent, saying so plainly. A confused loop should cost dozens of requests, not thousands.
8. **Fetch assets once.** Download images and icons to local storage when you need them, and never fetch wiki assets per frame, per render, or per message. Asset refetch loops have caused serious bandwidth incidents.

## If your client is an AI agent

Prompt instructions are soft enforcement: an agent forgets under long context and fans calls out. Enforce the rules at the tool boundary, in code, behind one cached client the model cannot route around. Then teach a lookup order: local cache first, structured APIs second, web search for exact titles only, and never HTML scraping.

## Sources

- MediaWiki API etiquette: https://www.mediawiki.org/wiki/API:Etiquette
- Weird Gloop on AI scraping load (March 2026): https://weirdgloop.org/blog/clankers
- OSRS Wiki real-time prices: https://oldschool.runescape.wiki/w/RuneScape:Real-time_Prices
- Weird Gloop public API: https://api.weirdgloop.org/

Checked 2026-12-09. Upstream policies change; re-check these pages before relying on specific limits.
