| Method | Endpoint | What it returns |
|---|---|---|
| `me` / `me` | GET /v1/me | What your key may do |
| `access` / `access` | GET /v1/access | The plan ladder, and how to get more access |
| `build_plan` / `buildPlan` | GET /v1/build-plan | What to build with Helious and how |
| `market_context` / `marketContext` | GET /v1/context | Why the market is moving: cross-asset context in one call |
| `rates` / `rates` | GET /v1/rates | Treasury yields, spreads and the curve regime |
| `treasury_curve` / `treasuryCurve` | GET /v1/treasury | The whole Treasury curve, 3M bill to 30Y bond, in one call |
| `curve_regime` / `curveRegime` | GET /v1/curve | Curve regime now, plus its past flips |
| `yields` / `yields` | GET /v1/yields | Treasury yields per session, back to 2000 |
| `rate_odds` / `rateOdds` | GET /v1/rate-odds | Fed rate cut and hike odds |
| `rate_path` / `ratePath` | GET /v1/rate-path | Every listed SOFR and fed funds contract, priced now and a year ago |
| `auctions` / `auctions` | GET /v1/auctions | Treasury auction results with the tail, in context |
| `treasury_issuance` / `treasuryIssuance` | GET /v1/treasury-issuance | Monthly US Treasury issuance and the cash balance behind it |
| `calendar` / `calendar` | GET /v1/calendar | The forward economic calendar |
| `calendar_history` / `calendarHistory` | GET /v1/calendar/history | One release's consensus record |
| `inflation` / `inflation` | GET /v1/inflation | Every US inflation measure with all four windows worked out |
| `jobs` / `jobs` | GET /v1/jobs | Every US employment measure with all four windows worked out |
| `series_list` / `seriesList` | GET /v1/series | All tracked economic series (v1 envelope) |
| `series` / `series` | GET /v1/series/{slug} | One economic series with history (v1 envelope) |
| `earnings` / `earnings` | GET /v1/earnings | Mega-cap earnings dates and EPS |
| `feed` / `feed` | GET /v1/feed | The Helious feed: posts and wire headlines, with their scores |
| `fx_board` / `fxBoard` | GET /v1/fx | FX momentum board: newest reading and history |
| `vol_board` / `volBoard` | GET /v1/vol | Implied volatility board: newest reading and history |
| `implied_move` / `impliedMove` | GET /v1/implied-move | Implied move: the one-day range the volatility indices price |
| `correlations` / `correlations` | GET /v1/correlations | Cross-asset correlation matrix: newest reading and history |
| `imbalance` / `imbalance` | GET /v1/imbalance | Helious market imbalance: market-on-open and market-on-close reads |
| `imbalance_for` / `imbalanceFor` | GET /v1/imbalance/{symbol} | One name's auction imbalance prints in one session |
| `momentum_score` / `momentumScore` | GET /v1/score | The Helious momentum score: newest reading and history |
| `nasdaq100` / `nasdaq100` | GET /v1/nasdaq100 | The NASDAQ-100, ranked best to worst on the session |
| `hormuz_transits` / `hormuzTransits` | GET /v1/hormuz | Strait of Hormuz transits per day |
| `ask` / `ask` | POST /v1/ask | Ask Helious on the API: one typed question, Pro and Ultimate |
| `squawk` / `squawk` | GET /v1/squawk | The spoken squawk: the lines read on air, with the clip to play |
| `squawk_clip` / `squawkClip` | GET /v1/squawk/clip/{clip_id} | One squawk clip as MP3 |
