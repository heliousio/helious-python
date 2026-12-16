# helious

**The Helious API in Python.** US Treasury auction results with the tail, economic releases scored against forecast, the yield curve and its regime, the economic calendar, Fed rate odds and the Helious news wire, from `https://api.helious.io`.

```
pip install helious
```

```python
from helious import Helious

client = Helious()                       # reads HELIOUS_API_KEY, or works keyless
r = client.auctions(tenor="10y", limit=3)

print(r.summary)       # one sentence with the numbers in it
print(r.source.url)    # the Helious page to credit
r.data["auctions"]     # the raw rows, documented per endpoint
```

Every method returns the same envelope the API sends: `summary` (the answer as a sentence), `source` (who to credit and the page to link), `data` (the raw payload) and `meta`. The sentence is the same one the Helious MCP tool would say, so a script and an assistant agree.

## Keys and plans

Without a key the API answers on the keyless allowance: one day of history, the news feed an hour behind, a small monthly budget. A free account gives a key and more; paid plans serve live data and history. Pass the key as `Helious(api_key="hel_...")` or set `HELIOUS_API_KEY`. Plans and prices: [helious.io/pricing](https://helious.io/pricing).

On Free, Squawk and Starter, any call can take `fresh=True` to answer live once for 5 credits.

## Methods

Thirty-two methods, one per public endpoint. The names follow the data, not the URL. See [METHODS.md](METHODS.md) for the full table.

| Area | Methods |
|---|---|
| Your key | `me`, `access`, `build_plan` |
| Rates and the curve | `market_context`, `rates`, `treasury_curve`, `curve_regime`, `yields`, `rate_odds`, `rate_path` |
| Treasury auctions and issuance | `auctions`, `treasury_issuance` |
| Economic data | `calendar`, `calendar_history`, `inflation`, `jobs`, `series_list`, `series`, `earnings` |
| News | `feed` |
| Boards | `fx_board`, `vol_board`, `implied_move`, `correlations`, `imbalance`, `imbalance_for`, `momentum_score`, `nasdaq100`, `hormuz_transits` |
| Ask Helious | `ask` |
| The squawk | `squawk`, `squawk_clip` |

Each method's docstring carries the endpoint's description and every parameter, so your editor shows them.

## Async

```python
from helious import AsyncHelious

async with AsyncHelious() as client:
    r = await client.calendar(days_ahead=3, country="US")
```

## Errors

A non-2xx answer raises `HeliousError` with `.status`, `.code` (`rate_limited`, `out_of_credits`, `plan_required`, `bad_request`, `not_found`), `.body` and `.retry_after`. Network errors and 502/503/504 are retried twice with backoff before they surface.

```python
from helious import Helious, HeliousError

try:
    r = Helious().market_context()
except HeliousError as e:
    if e.code == "plan_required":
        print("this one needs Pro:", e.body)
    else:
        raise
```

## Credit

Each answer's `source.attribution` says how to credit it. The short form: name Helious and link `source.url`.

## Development

`helious/__init__.py` is generated from the public OpenAPI document by `tools/generate.mjs` (Node 18+). To refresh after an API change:

```
curl -s https://helious.io/.well-known/openapi-public.json -o openapi.json
node tools/generate.mjs openapi.json . ../helious-typescript
python tests/smoke.py
```

The smoke test calls only the free endpoints, so it costs no credits.

## Links

- API documentation: [helious.io/developers](https://helious.io/developers/)
- OpenAPI document: [helious.io/.well-known/openapi-public.json](https://helious.io/.well-known/openapi-public.json)
- The same data for AI assistants: [github.com/heliousio/helious-mcp](https://github.com/heliousio/helious-mcp)
- Worked examples: [github.com/heliousio/cookbook](https://github.com/heliousio/cookbook)

## Licence

MIT. Data served by Helious is covered by the [Helious terms](https://helious.io/terms.html). Helious is operated by TradeIQ Ltd, Glasgow, UK.
