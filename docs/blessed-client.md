# Using osrs-lookup from your own code

`osrs-lookup` is the blessed client for OSRS wiki and Grand Exchange lookups in your own scripts and bots. It carries the etiquette layer with it: your code gets cached, rate-limited, budgeted lookups without implementing any of that. This page covers the four lookup families (`prices`, `search`, `page`, `bucket`) from the command line and from Python.

Both surfaces refuse to run without a configured contact. See [configuration.md](configuration.md).

## From the command line

Any language that can run a process and parse JSON can be a blessed client:

```bash
osrs-lookup prices latest --id 4151 --json
osrs-lookup search "raw lobster" --json
osrs-lookup page "Raw lobster" --json
osrs-lookup bucket --from infobox_item --select item_name --where item_name=Lobster --json
```

Every command prints one JSON envelope: `ok`, `data`, `error`, `meta`. `meta.cached` and `meta.upstream_requests` say what the call cost. [design.md](design.md) defines the envelope.

| Exit code | Meaning |
| --- | --- |
| `0` | Success |
| `2` | Usage or configuration error |
| `3` | Rate limited. Terminal: do not retry |
| `4` | Request budget spent. Stop fresh lookups for now; the next slot is not reserved |
| `5` | Upstream error |
| `6` | Structured table lookup unavailable |

Codes `3` and `4` are terminal states. Treat them as the end of the run and report the recovery condition the error carries; a retry loop cannot fix either.

## From Python

Python 3.11 or newer. A call returns the envelope the CLI prints on success and raises
`GatewayError` on failure, with the specific subclass naming the cause (`UsageError`,
`ConfigError`, `RateLimitedError`, `BudgetExhaustedError`, `UpstreamError`,
`BucketUnavailableError`). The CLI (`--json`) and the MCP tools catch those exceptions and
wrap them into a failure envelope instead, so both surfaces carry one contract.

```python
from osrs_lookup import lookups
from osrs_lookup.config import load_settings
from osrs_lookup.errors import GatewayError
from osrs_lookup.service import Gateway

settings = load_settings()  # contact from OSRS_LOOKUP_CONTACT or the user config file
gateway = Gateway(settings)  # one per process: cache, limiter and budget sit behind it
try:
    prices = lookups.prices(gateway, "latest", ids=[4151])
    search = lookups.search(gateway, "raw lobster")
    pages = lookups.page(gateway, ["Raw lobster"], intro=True)
    rows = lookups.bucket(
        gateway,
        table="infobox_item",
        select=["item_name"],
        where=["item_name=Lobster"],
    )
    for envelope in (prices, search, pages, rows):
        print(envelope.data)
except GatewayError as error:
    print(error.code, error.retryable, error.recovery, error.reset_at)
    # rate_limited and budget_exhausted carry retryable False and say how to recover
finally:
    gateway.close()
```

A repeat call served from the cache costs no upstream request.

## Rules for your own loop

- Build one `Gateway` per process and reuse it. Every process on the machine shares one cache, one rate limiter and one request budget.
- For repetitive work, keep concurrency at one and let the cache absorb repeats.
- On `rate_limited` or `budget_exhausted` (`error.retryable` is False in Python, `retryable: false` in the failure envelope), end the run and report. Recovery is to wait, not to retry.
- Respect the same rules in code you write outside this tool. [etiquette.md](etiquette.md) is the standalone reference.
