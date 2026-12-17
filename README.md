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

Without a key the API answers on the keyless allowance: one day of history, the news feed an hour behind, a small monthly budget shared by your network. A free account gives a key with its own monthly budget and the `fresh` flag; paid plans serve live data and history. Pass the key as `Helious(api_key="hel_...")` or set `HELIOUS_API_KEY`. Plans and prices: [helious.io/pricing](https://helious.io/pricing).

On Free, Squawk and Starter, every data method apart from the squawk can take `fresh=True` to answer live once for 5 credits.

## Methods

Thirty-two methods, one per public endpoint. The names follow the data, not the URL. See [METHODS.md](https://github.com/heliousio/helious-python/blob/main/METHODS.md) for the full table.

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
import asyncio
from helious import AsyncHelious

async def main():
    async with AsyncHelious() as client:
        r = await client.calendar(days_ahead=3, country="US")
        print(r.summary)

asyncio.run(main())
```

## Errors

A plan wall is not an error. When your plan does not reach an answer the call returns 200 with `data["locked"]` set and `data["next_step"]` saying what the plan would need; `r.locked` reads it.

```python
r = Helious().market_context()
if r.locked:
    print("this one needs Pro:", r.data.get("next_step"))
```

A non-2xx answer raises `HeliousError` with `.status`, `.code`, `.body` and `.retry_after`. A 400 code names what was refused: `unknown_event`, `unknown_country`, `unknown_detail`, `unknown_extended`, `unknown_lane` and `not_in_record` are among them, and `ask` answers `bad_request` for a missing question or one over 600 characters. None of these 400s is charged. A parameter that does not parse, such as `limit="abc"`, or a `limit` below 1, is refused with 422 `bad_parameter` and is not charged. The other codes include `bad_key` (401), `rate_limited` and `out_of_credits` (429), `daily_cap`, `not_found` (404), `plan_limit` (403, the squawk clip), `clip_expired`, `ask_unavailable` and `ask_paused` (503).

A network failure or a timeout is not a `HeliousError`. httpx raises its own exception (`httpx.ConnectError`, `httpx.ConnectTimeout`, `httpx.ReadTimeout` and so on); catch `httpx.TransportError` for all of them.

```python
from helious import Helious, HeliousError

try:
    r = Helious().auctions(tenor="10y")
except HeliousError as e:
    if e.code == "out_of_credits":
        print("budget spent until", e.body["error"].get("resets_on"))
    else:
        raise
```

GET requests are retried twice on a connection failure or a 502/503/504, unless the server asks for a longer wait. `ask` is never re-sent: a question is charged when it is answered, so a timeout surfaces as `httpx.ReadTimeout` after 120 seconds and the question is not repeated. `ask` has no `stream` option; the API's streaming mode is server-sent events, which a JSON client does not read.

## Credit

Each answer's `source.attribution` says how to credit it. The short form: name Helious and link `source.url`.

## Development

`helious/__init__.py` is generated from the public OpenAPI document by `tools/generate.mjs` (Node 18+). To refresh after an API change:

```
curl -s https://helious.io/.well-known/openapi-public.json -o openapi.json
node tools/generate.mjs openapi.json . ../helious-typescript
python tests/params.py
python tests/smoke.py
```

`tests/params.py` runs offline on a mock transport. The smoke test calls only `/v1/access` and `/v1/build-plan`, which are free, so it costs no credits.

## Links

- API documentation: [helious.io/developers](https://helious.io/developers/)
- OpenAPI document: [helious.io/.well-known/openapi-public.json](https://helious.io/.well-known/openapi-public.json)
- The same data for AI assistants: [github.com/heliousio/helious-mcp](https://github.com/heliousio/helious-mcp)
- Worked examples: [github.com/heliousio/cookbook](https://github.com/heliousio/cookbook)

## Licence

MIT. Data served by Helious is covered by the [Helious terms](https://helious.io/terms.html). Helious is operated by TradeIQ Ltd, Glasgow, UK.
