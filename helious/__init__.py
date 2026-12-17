"""Helious API client.

US Treasury auction results with the tail, economic releases scored against
forecast, the yield curve and its regime, the economic calendar, Fed odds and
the Helious news wire, from https://api.helious.io.

    from helious import Helious

    client = Helious()                  # reads HELIOUS_API_KEY, or works keyless
    r = client.auctions(tenor="10y", limit=3)
    print(r.summary)                    # one sentence with the numbers in it
    print(r.source.url)                 # the page to credit
    rows = r.data["auctions"]           # the raw data, documented per endpoint

Every method returns the API's envelope: "summary" (the answer as a
sentence), "source" (who to credit and the page to link), "data" (the raw
payload) and "meta". A plan wall is not an error: the call answers 200 with
"data.locked" set and "next_step" saying what the plan would need. A non-2xx
answer raises HeliousError with the HTTP status and the API's error code. A
network failure or a timeout raises the httpx exception itself
(httpx.ConnectError, httpx.ReadTimeout and so on), not HeliousError.

Retries: GET requests are retried twice on a connection failure or a
502/503/504, unless the server asks for a longer wait. POST requests (Ask
Helious) are never re-sent, because a question is charged when it is
answered.

This file is generated from the public OpenAPI document by
"tools/generate.mjs" in the repository. Edit the generator, not this file.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

__version__ = "0.1.3"
__all__ = ["Helious", "AsyncHelious", "Envelope", "Source", "HeliousError"]

DEFAULT_BASE_URL = "https://api.helious.io"
DEFAULT_TIMEOUT = 30.0
SLOW_READ_TIMEOUT = 120.0
_RETRY_STATUSES = {502, 503, 504}
_MAX_RETRY_AFTER = 10.0


class HeliousError(Exception):
    """A non-2xx answer from the API.

    "status" is the HTTP status. "code" is the API's error code when it sent
    one. A 400 code names what was refused, such as "unknown_event",
    "unknown_country", "unknown_detail", "unknown_extended", "unknown_lane" or
    "not_in_record"; ask answers "bad_request" (400) for a missing or
    too-long question. A parameter that does not parse (limit="abc") is
    "bad_parameter" (422). The other codes include "bad_key" (401),
    "rate_limited" and "out_of_credits" (429), "daily_cap", "not_found"
    (404), "plan_limit" (403, the squawk clip), "clip_expired",
    "ask_unavailable" and "ask_paused" (503). "body" is the parsed JSON body;
    for "out_of_credits" it carries "credits_left", "resets_on" and the links
    to top up or upgrade. "retry_after" is the Retry-After header in seconds
    when the server sent one.
    """

    def __init__(self, status: int, message: str, code: str | None = None, body: Any = None, retry_after: float | None = None):
        super().__init__(f"{status} {code or ''} {message}".strip())
        self.status = status
        self.code = code
        self.message = message
        self.body = body
        self.retry_after = retry_after

    def __reduce__(self):  # so the error survives pickling (multiprocessing, concurrent.futures)
        return (type(self), (self.status, self.message, self.code, self.body, self.retry_after))


@dataclass
class Source:
    """Who to credit for an answer, and the page to link."""

    name: str = "Helious"
    url: str = ""
    cite_as: str = ""
    attribution: str = ""
    live: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "Source":
        d = d or {}
        return cls(
            name=d.get("name", "Helious"),
            url=d.get("url", ""),
            cite_as=d.get("cite_as", ""),
            attribution=d.get("attribution", ""),
            live=d.get("live", ""),
            raw=d,
        )


@dataclass
class Envelope:
    """Every /v1 answer: the sentence first, then the source, then the data."""

    summary: str
    source: Source
    data: Any
    meta: dict[str, Any] = field(default_factory=dict)
    plan_limit: Any = None
    record_start: Any = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Envelope":
        return cls(
            summary=d.get("summary", ""),
            source=Source.from_dict(d.get("source")),
            data=d.get("data"),
            meta=d.get("meta") or {},
            plan_limit=d.get("plan_limit"),
            record_start=d.get("record_start"),
            raw=d,
        )

    @property
    def locked(self) -> bool:
        """True when the plan does not reach this answer (the data carries "locked")."""
        return bool(isinstance(self.data, dict) and self.data.get("locked"))

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            v = 1 if v else 0
        elif isinstance(v, (list, tuple)):
            v = ",".join(str(x) for x in v)
        out[k] = v
    return out


def _body(fields: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}


def _seg(value: Any) -> str:
    return quote(str(value), safe="")


def _retry_after(resp: httpx.Response) -> float | None:
    ra = resp.headers.get("retry-after")
    if not ra:
        return None
    try:
        return float(ra)
    except ValueError:
        return None


def _raise_for(resp: httpx.Response) -> None:
    if 200 <= resp.status_code < 300:
        return
    body: Any = None
    code = None
    message = resp.reason_phrase or "error"
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error", body)
            if isinstance(err, dict):
                code = err.get("code") or body.get("code")
                message = err.get("message") or err.get("reason") or body.get("message") or body.get("reason") or message
            elif isinstance(err, str):
                message = err
                code = body.get("code")
    except ValueError:
        message = (resp.text or message)[:300]
    raise HeliousError(resp.status_code, message, code=code, body=body, retry_after=_retry_after(resp))


def _may_retry(method: str, resp: httpx.Response | None, attempt: int, max_retries: int) -> bool:
    """GET only, on 502/503/504, unless the server asks for a long wait."""
    if method != "GET" or attempt >= max_retries or resp is None:
        return False
    if resp.status_code not in _RETRY_STATUSES:
        return False
    ra = _retry_after(resp)
    return ra is None or ra <= _MAX_RETRY_AFTER


class _Base:
    def __init__(self, api_key: str | None = None, *, base_url: str = DEFAULT_BASE_URL, timeout: float | httpx.Timeout | None = DEFAULT_TIMEOUT, max_retries: int = 2, user_agent: str | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get("HELIOUS_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        # Ask Helious sends nothing until the answer is written, so its read timeout is longer.
        base = timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout)
        read = None if base.read is None else max(base.read, SLOW_READ_TIMEOUT)
        self._slow_timeout = httpx.Timeout(connect=base.connect, read=read, write=base.write, pool=base.pool)
        self._headers = {
            "Accept": "application/json",
            "User-Agent": user_agent or f"helious-python/{__version__} httpx/{httpx.__version__}",
        }
        if self.api_key:
            self._headers["Authorization"] = f"Bearer {self.api_key}"


class Helious(_Base):
    """Synchronous client. Use it as a context manager to reuse the connection."""

    def __init__(self, api_key: str | None = None, **kw: Any):
        super().__init__(api_key, **kw)
        self._client = httpx.Client(base_url=self.base_url, headers=self._headers, timeout=self.timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "Helious":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        attempt = 0
        while True:
            try:
                resp = self._client.request(method, path, **kw)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # The request never reached the server, so a retry is safe for any method.
                if attempt >= self.max_retries:
                    raise
                time.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            if _may_retry(method, resp, attempt, self.max_retries):
                time.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            _raise_for(resp)
            return resp

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, slow: bool = False) -> Envelope:
        kw: dict[str, Any] = {"params": params or None, "json": json}
        if slow:
            kw["timeout"] = self._slow_timeout
        resp = self._send(method, path, **kw)
        return Envelope.from_dict(resp.json())

    def _request_bytes(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> bytes:
        resp = self._send(method, path, params=params or None, headers={"Accept": "*/*"})
        return resp.content

    def me(self) -> Envelope:
        """What your key may do.

        Your tier, rate limit, history depth and recent usage. A good first call for an agent.

        GET /v1/me
        """
        params = _clean({})
        return self._request("GET", "/v1/me", params=params)

    def access(self) -> Envelope:
        """The plan ladder, and how to get more access.

        Works without a key. Your tier, every plan, and the exact next step to relay to your user: how to make a free account, get a key, or subscribe. Agents should read this instead of guessing.

        GET /v1/access
        """
        params = _clean({})
        return self._request("GET", "/v1/access", params=params)

    def build_plan(self, *, goal: str | None = None, cadence: str | None = None, language: str | None = None, client: str | None = None) -> Envelope:
        """What to build with Helious and how.

        Works without a key and is never charged. For a stated goal (a macro system, a trading algorithm, a macro forecast) the calls in order, what each returns, what a pass and a month cost in credits at your cadence, what this caller has left, and the plan that covers it. With no goal, the three recipes in short form. The same answer as the get_build_plan MCP tool.

        Args:
            goal: What you are building, in your words. Empty returns the three recipes in short form.
            cadence: How often it will run, like every 15 minutes, hourly, daily, every trading day or weekly. Daily when empty, and the answer says so.
            language: python, javascript or another language, to point at the right sample.
            client: The client or stack it runs in, like claude, chatgpt, cursor or a script.

        GET /v1/build-plan
        """
        params = _clean({"goal": goal, "cadence": cadence, "language": language, "client": client})
        return self._request("GET", "/v1/build-plan", params=params)

    def market_context(self, *, fresh: bool | None = None) -> Envelope:
        """Why the market is moving: cross-asset context in one call.

        The whole cross-asset board (equities, the Treasury curve with its regime, FX, volatility, commodities and credit ETF proxies), every scored economic release behind it, and the Helious desk's read on what is driving the session. The read characterises the session rather than grading itself: event-driven (a print explains it and the tape confirms), event-adjacent (a print landed but the tape has not confirmed it), flow-driven (no scheduled catalyst, so positioning rather than data) or quiet. It is framed by the regime yields and stocks have actually been trading in, measured over Helious's own reaction archive. Start here for any 'why is the market doing this' question: it replaces five separate calls. Credit spreads ride along as measured high-yield and investment-grade OAS (daily index closes); HYG and LQD appear beside them as clearly labelled ETF price proxies, never as spreads. Prices in this answer are live on Pro and Ultimate; below those plans the price boards answer with the upgrade steps instead of numbers, though Starter still gets the Treasury curve 60 minutes behind.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/context
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", "/v1/context", params=params)

    def rates(self, *, fresh: bool | None = None) -> Envelope:
        """Treasury yields, spreads and the curve regime.

        The yields board, the 2s10s and other spreads, and the current curve regime (bull or bear, steepener or flattener) with the time it flipped. Live on Pro and Ultimate; Free, Squawk and Starter get the same board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/rates
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", "/v1/rates", params=params)

    def treasury_curve(self, *, fresh: bool | None = None) -> Envelope:
        """The whole Treasury curve, 3M bill to 30Y bond, in one call.

        One row per tenor from the 3M bill to the 30Y bond. Live on Pro and Ultimate; Free, Squawk and Starter get the same curve 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers. The regime label comes with it. Each tenor also carries its 52-week range, one-year and ten-year percentiles (range_52w, pct_1y, pct_10y) and a significance note like 'highest close since 2007' when the level is beyond everything back at least a year.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/treasury
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", "/v1/treasury", params=params)

    def curve_regime(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Curve regime now, plus its past flips.

        The current regime and the recorded history of regime changes. Use since to go back in time; your plan sets how far back you may go (1 day with no key, none with a free account key, 12 months on Starter, 24 months on Pro, 10 years on Ultimate). Below Pro the current regime and the flips run 60 minutes behind for 1 credit (live for 5 with fresh=1), and delayed_to names the cutoff.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/curve
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/curve", params=params)

    def yields(self, *, since: str | None = None, before: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Treasury yields per session, back to 2000.

        One row per session: the 17:00 New York closes as Helious recorded them, and before that ledger began the official daily Treasury yields, back to 2000, in the same shape and marked record 'official'. Part of the Treasury complex: served on Free, Squawk and Starter (end-of-day rows, 1 credit) and on Pro and Ultimate; without a key the upgrade steps come instead of numbers. The official rows come when you ask further back than the 17:00 record (an earlier since, or before); a call with neither stays on the 17:00 record. History depth follows your plan (10 years on Ultimate).

        Args:
            since: optional.
            before: Newest date to include, like 2018-12-31, to page further back.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/yields
        """
        params = _clean({"since": since, "before": before, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/yields", params=params)

    def rate_odds(self, *, fresh: bool | None = None) -> Envelope:
        """Fed rate cut and hike odds.

        What the fed funds futures market prices for each remaining FOMC meeting: the probability of a cut or a hike, the implied effective rate after each one, and the total move priced across the path. Computed by Helious from settlement prices against the EFFECTIVE fed funds rate, not the midpoint of the target range, because the contracts settle on the effective rate and the gap between the two would otherwise read as a probability. Live on every plan: a settlement price and a daily published rate have nothing to delay.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/rate-odds
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", "/v1/rate-odds", params=params)

    def rate_path(self, *, lane: str | None = None, history: bool | None = None, days: int | None = None, fresh: bool | None = None) -> Envelope:
        """Every listed SOFR and fed funds contract, priced now and a year ago.

        The whole quoted strip on both lanes: three-month SOFR futures and 30-day fed funds futures, every contract with the rate it implies now, six months ago and twelve months ago, which quarters it covers, which FOMC decisions fall inside it, and the pack it belongs to. Use it to see how the market's view of the path has moved rather than only where it sits. These are traded prices, but the same numbers are published on the public rate path page, so this answers on every tier, including keyless, and is never delayed.

        Args:
            lane: One lane only: sr3 for three-month SOFR, ff for fed funds. Omit for both. Any other value is refused with 400, code unknown_lane, and nothing is charged.
            history: Add each contract's own daily run of implied rates.
            days: Days of that daily run to include when history is true.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/rate-path
        """
        params = _clean({"lane": lane, "history": history, "days": days, "fresh": fresh})
        return self._request("GET", "/v1/rate-path", params=params)

    def auctions(self, *, limit: int | None = None, tenor: str | None = None, fresh: bool | None = None) -> Envelope:
        """Treasury auction results with the tail, in context.

        High yield, bid-to-cover, the tail against the when-issued yield, and who bought, per auction, within your plan's depth. tail_bps is null for bills, which have no when-issued market, and for any auction whose when-issued print was not captured; a negative tail_bps is a stop-through (the auction cleared below the when-issued yield, i.e. strong demand). Every row also carries vs_12m: that tenor's trailing twelve-auction averages for the tail, bid-to-cover and bidder split (withheld under 3 priors), plus pctile (the print's rank in the tenor's full captured history, withheld under 12 priors) and a significance note like 'the weakest bid-to-cover since 2024-03-12' when a print is beyond everything back at least a year. The print arrives with its own norm, so an agent can judge it without fetching history. The dataset is complete back through the official record: `record` marks each row desk (captured live by Helious, may carry a tail) or official (from the official auction record, no tail: the official record carries no when-issued yield). Pass `tenor` to ask about one part of the curve, which is what answers "how did the last 10-year auction go". With one tenor (tenor=10y), the answer adds stop_history: the stop yield of every auction of that tenor from the official record, as [date, yield] rows inside your plan's history window (10 years on Ultimate).

        Args:
            limit: optional.
            tenor: One tenor, like 10-year-note, 30-year-bond or 26-week-bill. Plain forms work too ('10y', '30 year'), as does a whole class: bills, notes, bonds, tips, frn. Reopenings of a tenor are included. An unknown value returns 400 with the list of valid tenors.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/auctions
        """
        params = _clean({"limit": limit, "tenor": tenor, "fresh": fresh})
        return self._request("GET", "/v1/auctions", params=params)

    def treasury_issuance(self, *, measures: str | None = None, history: bool | None = None, fresh: bool | None = None) -> Envelope:
        """Monthly US Treasury issuance and the cash balance behind it.

        How much the Treasury is selling and what it is holding: gross and net issuance by month, bills against coupons, the operating cash balance, and the quarterly refunding statement alongside it. Each measure carries its month, three month, six month and year windows already worked out. The latest reading answers on every tier, including keyless, because it is a single published figure. The monthly HISTORY behind it follows your plan's window (none on a free key, 12 months Starter, 24 months Pro, 10 years Ultimate); a call that hits the window still returns the newest month and adds a `plan_limit` block naming the month it reached back to (on Ultimate, the deepest window, a `record_start` block instead: no plan reads further back).

        Args:
            measures: Comma-separated measure keys. Omit for all.
            history: Add the monthly series for each measure returned, back as far as your plan's history window allows.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/treasury-issuance
        """
        params = _clean({"measures": measures, "history": history, "fresh": fresh})
        return self._request("GET", "/v1/treasury-issuance", params=params)

    def calendar(self, *, days_back: int | None = None, days_ahead: int | None = None, country: str | None = None, limit: int | None = None, detail: str | None = None, extended: int | None = None, fresh: bool | None = None) -> Envelope:
        """The forward economic calendar.

        Economic releases with forecasts, prior values and the actual once it prints, plus Fed speakers and auction times. Windowed: defaults to yesterday through the next 7 days, trimmed to the fields an answer is built from. Widen days_back / days_ahead for more, or filter by country. On the free tiers a print stays held for 60 minutes after it lands, the same hour /v1/feed holds the release card: its row shows status delayed and reveal_at in place of the actual. Paid plans see it live. A row's forecast is the market consensus; a High-impact year-over-year inflation row whose consensus has not landed may instead carry a value Helious works from the month-over-month consensus and the index levels, and that row carries forecast_implied: true until the consensus replaces it. A row without the key carries the consensus. A row whose time is a placeholder, not a published minute (the publisher keeps no fixed time), carries time_tentative: true; past its time with no actual it reads passed, but the number may still be to come. Each row's status is due (it has not happened yet), printed (the actual is on the row), passed (its time has gone and the row shows no actual: a number not captured yet, or an event that carries none, like a speech or a holiday) or delayed. detail=full adds to each row, where they apply: id (one per scheduled release; a release moved to another day gets a new id), series (one key for the same indicator every month), currency, period (the month or day the number reports on), revised (the revised previous), forecast_value, previous_value, actual_value and revised_value (the numbers, all four in the one scale the row states), scale (K, M, B or T: multiply by a thousand, a million, a billion or a trillion; absent means the numbers stand as they are), unit (% for a percentage, otherwise as the release states it) and actual_at (when Helious captured the print, UTC). A key that does not apply is left out, never null, and a number is left out when the row's text does not settle its scale. On a held row the actual, the revised previous, their numbers and actual_at are all withheld until reveal_at. A detail value other than compact or full is refused with 400 unknown_detail.

        Args:
            days_back: Days of already-printed events to include.
            days_ahead: Days ahead to include.
            country: Two-letter country or bloc: US, EU, GB, JP or DE. UK and EMU are read as GB and EU. Empty means all five.
            limit: Most events to return: up to 500, or up to 2000 with detail=full. When data.matched is larger than data.shown the page was cut; raise limit or narrow the window.
            detail: full adds the fields a program needs to each row: id, series, currency, period, revised, forecast_value, previous_value, actual_value, revised_value, scale, unit and actual_at. Left out, each row is the compact one.
            extended: 1 adds the extended calendar: the low-importance rows of the euro area, the UK, Japan and Germany. Each such row carries extended: true; detail=full adds its id, series, currency, period, numbers, scale and unit exactly as for a main-calendar row. These are calendar-only rows: schedule, forecast, previous and the actual, read every few seconds around the release time and every five minutes otherwise, and pushed on the stream when they change. They have no sigma score and no direct capture lane, so an actual can arrive a minute or more after a main-calendar row's would. The extended calendar holds the last three days and the next thirty, whatever days_back asks for. Prints follow the plan's hold like every other row. A public holiday on it is a row of type holiday, dated on its civil day at 12:00 UTC like the main calendar's own holidays. For a minute or two after a restart, and for longer only while the calendar's source is not answering, an instance may not hold the extended calendar yet: the request is then refused with 503, code extended_loading and a Retry-After header, and nothing is charged; the same request without extended answers at once. Any other value is refused with 400, code unknown_extended.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/calendar
        """
        params = _clean({"days_back": days_back, "days_ahead": days_ahead, "country": country, "limit": limit, "detail": detail, "extended": extended, "fresh": fresh})
        return self._request("GET", "/v1/calendar", params=params)

    def calendar_history(self, event: str, *, country: str | None = None, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """One release's consensus record.

        One release's consensus record, newest first: for each past print the consensus that stood, the first actual, the previous and the revised prior, with its surprise. Helious holds this record for every numeric release on its calendar for the US, the euro area, the UK, Japan and Germany, as far back as your plan's history window reads (12 months on Starter, 24 on Pro, 10 years on Ultimate). These rows are held, not captured: Helious's own captured first prints are the prints on /v1/series/{slug}. The rows follow your plan's history window (1 day keyless, none on Free, 12 months Starter, 24 months Pro, 10 years Ultimate), at most 520 rows a call. data carries event (name, country, slug where the release has a /v1/series hub, canon, unit, scale), rows, count and since (where this answer's window starts). Where the record runs past your window, meta.clamped is true and plan_limit names the plan that reads further back; where no plan reads further, record_start says so. On the free tiers a print younger than 60 minutes is left out until the hour passes. A release dated ahead is on /v1/calendar, not here.

        Args:
            event: The release: a /v1/series slug like cpi, a release name as the calendar prints it like Consumer Price Index (MoM), or that name with its country prefix like GB: Retail Sales (MoM).
            country: US, EU, GB, JP or DE. Narrows a name several countries share.
            since: The oldest release date to include, never earlier than your plan's window.
            limit: Most rows to return, newest first.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/calendar/history
        """
        params = _clean({"event": event, "country": country, "since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/calendar/history", params=params)

    def inflation(self, *, measures: str | None = None, history: bool | None = None, window: int | None = None, fresh: bool | None = None) -> Envelope:
        """Every US inflation measure with all four windows worked out.

        Headline and core CPI and PCE, supercore, the trimmed means, the median, the sticky and flexible splits, the CPI components, and what markets expect next. Each measure returns its year-over-year reading plus 1, 3 and 6-month annualised, so no caller has to annualise anything itself. Also reports which parts of the basket are driving the headline rate over the last year. The latest reading answers on every tier, including keyless, because it is a single published figure. For the first 60 minutes after a print that feeds this board, Sample and Free get the board without it, and `held_until` says when it joins. The monthly HISTORY behind it follows your plan's window (none on a free key, 12 months Starter, 24 months Pro, 10 years Ultimate); a call that hits the window still returns the newest month and adds a `plan_limit` block naming the month it reached back to (on Ultimate, the deepest window, a `record_start` block instead: no plan reads further back).

        Args:
            measures: Comma-separated measure keys, such as core_cpi,core_pce. Omit for all.
            history: Add the monthly series for each measure returned, back as far as your plan's history window allows.
            window: Months of history to include when history is true.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/inflation
        """
        params = _clean({"measures": measures, "history": history, "window": window, "fresh": fresh})
        return self._request("GET", "/v1/inflation", params=params)

    def jobs(self, *, measures: str | None = None, history: bool | None = None, window: int | None = None, fresh: bool | None = None) -> Envelope:
        """Every US employment measure with all four windows worked out.

        Total nonfarm payrolls split into private and government, the ten private supersectors, federal, state and local government, ADP's own private count by sector, initial and continuing jobless claims, and JOLTS openings, hires, quits and layoffs including openings by sector. Each measure returns its monthly change plus 3, 6 and 12-month windows, in THOUSANDS (jobs for payrolls and ADP, people for claims and JOLTS hires, quits and layoffs, openings for JOLTS openings; claims are monthly averages of the weekly figure), so no caller has to difference anything itself. A measure whose newest month is the first print taken from the wire carries `provisional: true` until the full report is on the board. Also reports which sectors drove the headline change, and those parts sum to it exactly because they are counts of people rather than weighted index numbers. Percentages such as the unemployment, participation and quits rates ride in a separate `standing` block, because a percentage and a count cannot share an axis. The latest reading answers on every tier, including keyless, because it is a single published figure. For the first 60 minutes after a print that feeds this board, Sample and Free get the board without it, and `held_until` says when it joins. The monthly HISTORY behind it follows your plan's window (none on a free key, 12 months Starter, 24 months Pro, 10 years Ultimate); a call that hits the window still returns the newest month and adds a `plan_limit` block naming the month it reached back to (on Ultimate, the deepest window, a `record_start` block instead: no plan reads further back).

        Args:
            measures: Comma-separated measure keys, such as payrolls,edhealth,openings. Omit for all.
            history: Add the monthly series for each measure returned, back as far as your plan's history window allows.
            window: Months of history to include when history is true.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/jobs
        """
        params = _clean({"measures": measures, "history": history, "window": window, "fresh": fresh})
        return self._request("GET", "/v1/jobs", params=params)

    def series_list(self, *, fresh: bool | None = None) -> Envelope:
        """All tracked economic series (v1 envelope).

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/series
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", "/v1/series", params=params)

    def series(self, slug: str, *, fresh: bool | None = None) -> Envelope:
        """One economic series with history (v1 envelope).

        official_history is the published table of values: the newest 36 observations on every plan, and beyond them every observation inside your plan's history window (10 years on Ultimate). consensus_history is the consensus record Helious holds for the release: rows (ConsensusRow, newest first, the same shape as /v1/calendar/history) inside your plan's history window, at most 520, count, clamped (true when the plan's window withheld older rows, which a deeper plan reads) and a note. These rows are held, not captured; prints carries Helious's own captured first prints. Where the record runs past your window, the plan_limit wall counts its first day.

        Args:
            slug: required.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/series/{slug}
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", f"/v1/series/{_seg(slug)}", params=params)

    def earnings(self, *, symbol: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Mega-cap earnings dates and EPS.

        When a US mega-cap reports, whether that date is confirmed or still an estimate, whether it prints before the open or after the close, the consensus EPS, and once it lands the reported EPS with its beat or miss. Pass symbol for one name.

        Args:
            symbol: One or more tickers, comma separated, like AAPL. Empty returns every name tracked.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/earnings
        """
        params = _clean({"symbol": symbol, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/earnings", params=params)

    def feed(self, *, q: str | None = None, categories: str | None = None, kind: str | None = None, topics: str | None = None, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """The Helious feed: posts and wire headlines, with their scores.

        The Helious feed, newest first. Three kinds of item, told apart by `kind`. A post (kind post) is what Helious publishes: economic releases with their surprise, auction results, board updates, the daily brief, FOMC minutes and live squawk lines. A headline (kind headline) is a wire headline: breaking news, geopolitics, official statements, central bank speakers, bank and business notes. Every item has a stable id for duplicate detection and two score channels on a -10 to +10 scale: score and direction for bonds, equity_score and equity_direction for stocks. One story can be bullish for bonds and bearish for stocks (weak tech earnings: shares fall, money moves into Treasuries), so filter on the channel you trade. topic says what the item is about, and it is the code the Helious terminal prints on the row (equities, bonds, cb, geo, data, chatter); category says only which lane it came in on, so a stock story off the news wire has category news and topic equities. Most items carry helious_read, Helious's plain-English line on why it matters. A headline also carries carried_at (when it crossed the Helious wire; created_at is the story's own timestamp) and thread_id, a URL-free hash that stays the same when a story is retitled, so a collector can see one story twice. No headline carries a link or an image. A research item (kind research) is a licensed sell-side research note the Helious desk read whole: its title, the house whose view it is (house, the attribution the licence asks for), the two score channels, carried_at, and the desk's digest in digest (summary, what is new, key findings, lean and confidence, quotes verified against the note); never the note's own text or link. The digest is the house's call read by the desk, not Helious's own view; credit the house named in house when you quote it. Depth follows your plan: 1 day with no key, none with a free account key, 12 months on Starter, 24 months on Pro, 10 years on Ultimate. That depth is the permanent posts (releases, auctions, desk posts, the brief, the minutes). Headlines are kept 7 days whatever the plan (official statements and Fed speakers 400 days), and so are squawk lines and the board lanes. Both kinds are delayed 60 minutes on the keyless and free tiers and live from Starter up: a post is held 60 minutes from created_at, a headline or a research item 60 minutes from the later of created_at and carried_at, so each is held at least a full hour from the moment it crossed the wire. q filters by word; categories narrows to chosen lanes (a category that does not exist is a 400 listing every name); kind narrows to headline, post or research; topics narrows to what items are about, matching the topic or the secondary topic (topics=equities finds every stock story, categories=equities only the equities lane). since moves the window's start later (a date or an ISO 8601 time; never earlier than your plan's depth, and meta.since says where the window started). q reads at most its first 8 distinct words. Every filter searches the whole window, and data.matched counts every match.

        Args:
            q: optional.
            categories: Comma-separated lanes. Post lanes: release, auction, desk, brief, narrative, volboard, corr, fx, hormuz, squawk, live_event, minutes. Headline lanes: news, geo, bank, official, fed_speak, equities. Research lane: research. Empty means all.
            kind: headline for the wire headlines, post for the posts the desk writes, research for the licensed research notes the desk digests. Empty means all three.
            topics: Comma-separated topics: what an item is about, the code the Helious terminal prints on the row. equities (EQ), bonds (BONDS), cb (central banks), geo (geopolitics), data (macro prints), chatter (political and market voices), desk and narrative (Helious's own cards), and energy and fx, which are only ever a secondary topic. An item matches on its topic or its secondary topic, as the terminal's tabs do: bonds also finds a Fed story whose secondary topic is bonds. A topic that does not exist is a 400 listing every name. Empty means all.
            since: Only items published at or after this date or ISO 8601 time (created_at). A time with no offset is read as UTC. It can move the window's start later, never earlier than your plan's history depth; meta.since says where the window started. When it asks for more than your plan holds and older items exist, meta.clamped is true and plan_limit says what a deeper plan reaches; when no plan reads further back than your window already does, meta.clamped is false and record_start says the first day any plan reads. Empty, or a value that is not a date or time, means the whole window, as on every /v1 endpoint that takes since.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/feed
        """
        params = _clean({"q": q, "categories": categories, "kind": kind, "topics": topics, "since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/feed", params=params)

    def fx_board(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """FX momentum board: newest reading and history.

        Seven major currencies scored against the basket. current is the newest board; history is past boards back to since, within your plan's depth. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/fx
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/fx", params=params)

    def vol_board(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Implied volatility board: newest reading and history.

        VIX and the other vol gauges with their one-year percentile. Same shape as /v1/fx, plus data.implied_move: the implied-move board (the /v1/implied-move payload) on the same market axis. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/vol
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/vol", params=params)

    def implied_move(self, *, fresh: bool | None = None) -> Envelope:
        """Implied move: the one-day range the volatility indices price.

        MOVE / sqrt(252) as a basis-point day on each Treasury yield (2, 5, 10, 30-year) with the range it puts around the yield, and as ticks and dollars on ZT, ZF, ZN, TN, ZB and UB through an approximate duration per contract; VIX on SPY and VXN on QQQ in percent and points; VVIX as the VIX's own day; and used_pct, how much of each implied move today has used. Computed on every quote poll from the same board the terminal shows. Live on Pro and Ultimate; Free, Squawk and Starter get the hour-old board for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/implied-move
        """
        params = _clean({"fresh": fresh})
        return self._request("GET", "/v1/implied-move", params=params)

    def correlations(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Cross-asset correlation matrix: newest reading and history.

        Stocks, bonds, the dollar, gold and oil over 30 to 120 day windows. Same shape as /v1/fx. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/correlations
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/correlations", params=params)

    def imbalance(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Helious market imbalance: market-on-open and market-on-close reads.

        Net dollar imbalance into the opening and closing auctions (shares not paired at the reference price, times the stock's previous close, buys less sells) over every NYSE listed company (nyse) and the S&P 500 names the feed carries (spx, coverage stated in the read), with the ten largest single names to buy and to sell, the paired volume and a plain-English read; `tiers` gives each basket's cut-offs in USD (below `small_below_usd` reads small, from `large_from_usd` large). Reads land at 9:28 and 9:29 ET for the open and 15:50, 15:55 and 15:58 ET for the close (three hours earlier for the close on a 1pm early close, none on an exchange holiday; `schedule` gives today's and the next session's moments in UTC); `open` and `close` carry the newest read of each, `reads` the ones behind them. Every read is stored, so `since` reaches back through the plan's history window. Helious calculates every figure itself from each listing's own auction print. Nasdaq-listed names are not on the feed. Live on Pro and Ultimate; Free, Squawk and Starter get each read the moment its auction prints (9:30 ET for the open, 4:00 PM ET for the close) for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/imbalance
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/imbalance", params=params)

    def imbalance_for(self, symbol: str, *, date: str | None = None, fresh: bool | None = None) -> Envelope:
        """One name's auction imbalance prints in one session.

        Every read of the open and the close for one symbol, newest first: side, shares, price (the previous close the print is marked at), dollars, paired shares and the exchange's clearing price. The newest session by default; date=YYYY-MM-DD reads any stored session inside the plan's history window. Covers every NYSE main-board listing, companies and the NYSE-listed ETFs; a Nasdaq or NYSE Arca listing (SPY, QQQ) answers on_feed=false. Same plan rules as /v1/imbalance: on Free, Squawk and Starter each read opens when its auction prints.

        Args:
            symbol: required.
            date: An ET session date, YYYY-MM-DD. Empty reads the newest session.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/imbalance/{symbol}
        """
        params = _clean({"date": date, "fresh": fresh})
        return self._request("GET", f"/v1/imbalance/{_seg(symbol)}", params=params)

    def momentum_score(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """The Helious momentum score: newest reading and history.

        Helious's own gauge of the session, bonds and equities each on a -10 to +10 scale (positive bullish for that asset, negative bearish), with a 0 to 100 strength and the desk's signal label, plus the quarter-hour history. It is the momentum score the Helious terminal shows: a blend of the scored headlines and the live tape, recomputed as either moves, a reading of the desk and never a market fact or a forecast. Same shape as /v1/fx. Live on Pro and Ultimate; Free, Squawk and Starter get the reading 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers. The stream pushes the same reading as {type:'score'} when it moves.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/score
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return self._request("GET", "/v1/score", params=params)

    def nasdaq100(self, *, limit: int | None = None, symbol: str | None = None, fresh: bool | None = None) -> Envelope:
        """The NASDAQ-100, ranked best to worst on the session.

        Every NASDAQ-100 stock with price, change, sector and rank, sorted by the session's move. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers. limit trims the list; the laggard rides along so the bottom of the board is visible even on a short slice. Pass symbol to ask about one company instead of the whole board.

        Args:
            limit: optional.
            symbol: One or more NASDAQ-100 tickers, comma separated, like AAPL. Returns that name's price, session move and rank on the board. Empty returns the whole ranked board.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/nasdaq100
        """
        params = _clean({"limit": limit, "symbol": symbol, "fresh": fresh})
        return self._request("GET", "/v1/nasdaq100", params=params)

    def hormuz_transits(self, *, days: int | None = None, fresh: bool | None = None) -> Envelope:
        """Strait of Hormuz transits per day.

        Ships through the strait per day, split tanker and cargo, measured by Helious from live ship tracking. `data.daily_crossings` adds the newest full day, today so far and a 7-day mean from a daily crossings count refreshed every 30 minutes: a wider count than the measured `days` rows, never compared to the pre-crisis norm. Its own `days` are Helious's stored daily record, as deep as your plan allows, and `vs_weekly_record` gives how many times the weekly record it ran over the same days.

        Args:
            days: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/hormuz
        """
        params = _clean({"days": days, "fresh": fresh})
        return self._request("GET", "/v1/hormuz", params=params)

    def ask(self, question: str, *, thread_id: str | None = None, tz: str | None = None) -> Envelope:
        """Ask Helious on the API: one typed question, Pro and Ultimate.

        The terminal's assistant, the same engine and the same credit wallet. Pro and Ultimate only: every other plan receives the upgrade steps in the normal envelope and spends nothing. Send a JSON body with question and, to continue a conversation, the thread_id an earlier answer returned. The default answer is one JSON envelope: the answer's first paragraph as the summary, then answer, thread_id, the sources it read, any charts and what was charged (also in meta and the X-Credits-Charged and X-Credits-Remaining headers). With stream=1 (or Accept: text/event-stream) the answer streams as the terminal's server-sent events: meta, thinking, delta, chart, sources, done, or wall, refused, error. The delta events are the draft as it is written; the text in done is the answer, with any words the draft dropped left out, and done carries credits_charged. A question costs 10 credits on Pro and nothing on Ultimate, which has a fair use of 100 questions a day shared with the terminal; at most 4 a minute on every plan. A refusal, a wall, an error and a JSON caller that hangs up before the answer is complete cost nothing.

        Args:
            question: required.
            thread_id: optional.
            tz: An IANA zone for the clocks in the answer.

        POST /v1/ask
        """
        body = _body({"question": question, "thread_id": thread_id, "tz": tz})
        params = _clean({})
        return self._request("POST", "/v1/ask", params=params, json=body, slow=True)

    def squawk(self, *, limit: int | None = None) -> Envelope:
        """The spoken squawk: the lines read on air, with the clip to play.

        The lines the Helious desk read on air in the last 24 hours, newest first, each with its id, kind, the words, the clock, and audio_url while the clip's audio lives (about 15 minutes after it airs). Pro and Ultimate only, included in the plan like the stream, so it spends no credit; every other plan receives the upgrade steps in the normal envelope. The live push is the stream's {type:'squawk'} message (id, kind, text, at, url, expires_at, audio_until: expires_at is how long the line is news, audio_until how long the clip is held). The transcribed live events are a different thing, at /api/squawk/sessions.

        Args:
            limit: optional.

        GET /v1/squawk
        """
        params = _clean({"limit": limit})
        return self._request("GET", "/v1/squawk", params=params)

    def squawk_clip(self, clip_id: str) -> bytes:
        """One squawk clip as MP3.

        The clip for one line, by the id GET /v1/squawk or the stream's squawk message carried, as audio/mpeg. Pro and Ultimate only, on a key or an OAuth token; 403 with the upgrade steps in the body below those plans, 404 once the clip has expired. Nothing is charged.

        Args:
            clip_id: required.

        GET /v1/squawk/clip/{clip_id}
        """
        return self._request_bytes("GET", f"/v1/squawk/clip/{_seg(clip_id)}", params=_clean({}))


class AsyncHelious(_Base):
    """Asynchronous client on httpx.AsyncClient. Same methods, awaitable."""

    def __init__(self, api_key: str | None = None, **kw: Any):
        super().__init__(api_key, **kw)
        self._client = httpx.AsyncClient(base_url=self.base_url, headers=self._headers, timeout=self.timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "AsyncHelious":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        import asyncio

        attempt = 0
        while True:
            try:
                resp = await self._client.request(method, path, **kw)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if attempt >= self.max_retries:
                    raise
                await asyncio.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            if _may_retry(method, resp, attempt, self.max_retries):
                await asyncio.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            _raise_for(resp)
            return resp

    async def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, slow: bool = False) -> Envelope:
        kw: dict[str, Any] = {"params": params or None, "json": json}
        if slow:
            kw["timeout"] = self._slow_timeout
        resp = await self._send(method, path, **kw)
        return Envelope.from_dict(resp.json())

    async def _request_bytes(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> bytes:
        resp = await self._send(method, path, params=params or None, headers={"Accept": "*/*"})
        return resp.content

    async def me(self) -> Envelope:
        """What your key may do.

        Your tier, rate limit, history depth and recent usage. A good first call for an agent.

        GET /v1/me
        """
        params = _clean({})
        return await self._request("GET", "/v1/me", params=params)

    async def access(self) -> Envelope:
        """The plan ladder, and how to get more access.

        Works without a key. Your tier, every plan, and the exact next step to relay to your user: how to make a free account, get a key, or subscribe. Agents should read this instead of guessing.

        GET /v1/access
        """
        params = _clean({})
        return await self._request("GET", "/v1/access", params=params)

    async def build_plan(self, *, goal: str | None = None, cadence: str | None = None, language: str | None = None, client: str | None = None) -> Envelope:
        """What to build with Helious and how.

        Works without a key and is never charged. For a stated goal (a macro system, a trading algorithm, a macro forecast) the calls in order, what each returns, what a pass and a month cost in credits at your cadence, what this caller has left, and the plan that covers it. With no goal, the three recipes in short form. The same answer as the get_build_plan MCP tool.

        Args:
            goal: What you are building, in your words. Empty returns the three recipes in short form.
            cadence: How often it will run, like every 15 minutes, hourly, daily, every trading day or weekly. Daily when empty, and the answer says so.
            language: python, javascript or another language, to point at the right sample.
            client: The client or stack it runs in, like claude, chatgpt, cursor or a script.

        GET /v1/build-plan
        """
        params = _clean({"goal": goal, "cadence": cadence, "language": language, "client": client})
        return await self._request("GET", "/v1/build-plan", params=params)

    async def market_context(self, *, fresh: bool | None = None) -> Envelope:
        """Why the market is moving: cross-asset context in one call.

        The whole cross-asset board (equities, the Treasury curve with its regime, FX, volatility, commodities and credit ETF proxies), every scored economic release behind it, and the Helious desk's read on what is driving the session. The read characterises the session rather than grading itself: event-driven (a print explains it and the tape confirms), event-adjacent (a print landed but the tape has not confirmed it), flow-driven (no scheduled catalyst, so positioning rather than data) or quiet. It is framed by the regime yields and stocks have actually been trading in, measured over Helious's own reaction archive. Start here for any 'why is the market doing this' question: it replaces five separate calls. Credit spreads ride along as measured high-yield and investment-grade OAS (daily index closes); HYG and LQD appear beside them as clearly labelled ETF price proxies, never as spreads. Prices in this answer are live on Pro and Ultimate; below those plans the price boards answer with the upgrade steps instead of numbers, though Starter still gets the Treasury curve 60 minutes behind.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/context
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", "/v1/context", params=params)

    async def rates(self, *, fresh: bool | None = None) -> Envelope:
        """Treasury yields, spreads and the curve regime.

        The yields board, the 2s10s and other spreads, and the current curve regime (bull or bear, steepener or flattener) with the time it flipped. Live on Pro and Ultimate; Free, Squawk and Starter get the same board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/rates
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", "/v1/rates", params=params)

    async def treasury_curve(self, *, fresh: bool | None = None) -> Envelope:
        """The whole Treasury curve, 3M bill to 30Y bond, in one call.

        One row per tenor from the 3M bill to the 30Y bond. Live on Pro and Ultimate; Free, Squawk and Starter get the same curve 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers. The regime label comes with it. Each tenor also carries its 52-week range, one-year and ten-year percentiles (range_52w, pct_1y, pct_10y) and a significance note like 'highest close since 2007' when the level is beyond everything back at least a year.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/treasury
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", "/v1/treasury", params=params)

    async def curve_regime(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Curve regime now, plus its past flips.

        The current regime and the recorded history of regime changes. Use since to go back in time; your plan sets how far back you may go (1 day with no key, none with a free account key, 12 months on Starter, 24 months on Pro, 10 years on Ultimate). Below Pro the current regime and the flips run 60 minutes behind for 1 credit (live for 5 with fresh=1), and delayed_to names the cutoff.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/curve
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/curve", params=params)

    async def yields(self, *, since: str | None = None, before: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Treasury yields per session, back to 2000.

        One row per session: the 17:00 New York closes as Helious recorded them, and before that ledger began the official daily Treasury yields, back to 2000, in the same shape and marked record 'official'. Part of the Treasury complex: served on Free, Squawk and Starter (end-of-day rows, 1 credit) and on Pro and Ultimate; without a key the upgrade steps come instead of numbers. The official rows come when you ask further back than the 17:00 record (an earlier since, or before); a call with neither stays on the 17:00 record. History depth follows your plan (10 years on Ultimate).

        Args:
            since: optional.
            before: Newest date to include, like 2018-12-31, to page further back.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/yields
        """
        params = _clean({"since": since, "before": before, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/yields", params=params)

    async def rate_odds(self, *, fresh: bool | None = None) -> Envelope:
        """Fed rate cut and hike odds.

        What the fed funds futures market prices for each remaining FOMC meeting: the probability of a cut or a hike, the implied effective rate after each one, and the total move priced across the path. Computed by Helious from settlement prices against the EFFECTIVE fed funds rate, not the midpoint of the target range, because the contracts settle on the effective rate and the gap between the two would otherwise read as a probability. Live on every plan: a settlement price and a daily published rate have nothing to delay.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/rate-odds
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", "/v1/rate-odds", params=params)

    async def rate_path(self, *, lane: str | None = None, history: bool | None = None, days: int | None = None, fresh: bool | None = None) -> Envelope:
        """Every listed SOFR and fed funds contract, priced now and a year ago.

        The whole quoted strip on both lanes: three-month SOFR futures and 30-day fed funds futures, every contract with the rate it implies now, six months ago and twelve months ago, which quarters it covers, which FOMC decisions fall inside it, and the pack it belongs to. Use it to see how the market's view of the path has moved rather than only where it sits. These are traded prices, but the same numbers are published on the public rate path page, so this answers on every tier, including keyless, and is never delayed.

        Args:
            lane: One lane only: sr3 for three-month SOFR, ff for fed funds. Omit for both. Any other value is refused with 400, code unknown_lane, and nothing is charged.
            history: Add each contract's own daily run of implied rates.
            days: Days of that daily run to include when history is true.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/rate-path
        """
        params = _clean({"lane": lane, "history": history, "days": days, "fresh": fresh})
        return await self._request("GET", "/v1/rate-path", params=params)

    async def auctions(self, *, limit: int | None = None, tenor: str | None = None, fresh: bool | None = None) -> Envelope:
        """Treasury auction results with the tail, in context.

        High yield, bid-to-cover, the tail against the when-issued yield, and who bought, per auction, within your plan's depth. tail_bps is null for bills, which have no when-issued market, and for any auction whose when-issued print was not captured; a negative tail_bps is a stop-through (the auction cleared below the when-issued yield, i.e. strong demand). Every row also carries vs_12m: that tenor's trailing twelve-auction averages for the tail, bid-to-cover and bidder split (withheld under 3 priors), plus pctile (the print's rank in the tenor's full captured history, withheld under 12 priors) and a significance note like 'the weakest bid-to-cover since 2024-03-12' when a print is beyond everything back at least a year. The print arrives with its own norm, so an agent can judge it without fetching history. The dataset is complete back through the official record: `record` marks each row desk (captured live by Helious, may carry a tail) or official (from the official auction record, no tail: the official record carries no when-issued yield). Pass `tenor` to ask about one part of the curve, which is what answers "how did the last 10-year auction go". With one tenor (tenor=10y), the answer adds stop_history: the stop yield of every auction of that tenor from the official record, as [date, yield] rows inside your plan's history window (10 years on Ultimate).

        Args:
            limit: optional.
            tenor: One tenor, like 10-year-note, 30-year-bond or 26-week-bill. Plain forms work too ('10y', '30 year'), as does a whole class: bills, notes, bonds, tips, frn. Reopenings of a tenor are included. An unknown value returns 400 with the list of valid tenors.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/auctions
        """
        params = _clean({"limit": limit, "tenor": tenor, "fresh": fresh})
        return await self._request("GET", "/v1/auctions", params=params)

    async def treasury_issuance(self, *, measures: str | None = None, history: bool | None = None, fresh: bool | None = None) -> Envelope:
        """Monthly US Treasury issuance and the cash balance behind it.

        How much the Treasury is selling and what it is holding: gross and net issuance by month, bills against coupons, the operating cash balance, and the quarterly refunding statement alongside it. Each measure carries its month, three month, six month and year windows already worked out. The latest reading answers on every tier, including keyless, because it is a single published figure. The monthly HISTORY behind it follows your plan's window (none on a free key, 12 months Starter, 24 months Pro, 10 years Ultimate); a call that hits the window still returns the newest month and adds a `plan_limit` block naming the month it reached back to (on Ultimate, the deepest window, a `record_start` block instead: no plan reads further back).

        Args:
            measures: Comma-separated measure keys. Omit for all.
            history: Add the monthly series for each measure returned, back as far as your plan's history window allows.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/treasury-issuance
        """
        params = _clean({"measures": measures, "history": history, "fresh": fresh})
        return await self._request("GET", "/v1/treasury-issuance", params=params)

    async def calendar(self, *, days_back: int | None = None, days_ahead: int | None = None, country: str | None = None, limit: int | None = None, detail: str | None = None, extended: int | None = None, fresh: bool | None = None) -> Envelope:
        """The forward economic calendar.

        Economic releases with forecasts, prior values and the actual once it prints, plus Fed speakers and auction times. Windowed: defaults to yesterday through the next 7 days, trimmed to the fields an answer is built from. Widen days_back / days_ahead for more, or filter by country. On the free tiers a print stays held for 60 minutes after it lands, the same hour /v1/feed holds the release card: its row shows status delayed and reveal_at in place of the actual. Paid plans see it live. A row's forecast is the market consensus; a High-impact year-over-year inflation row whose consensus has not landed may instead carry a value Helious works from the month-over-month consensus and the index levels, and that row carries forecast_implied: true until the consensus replaces it. A row without the key carries the consensus. A row whose time is a placeholder, not a published minute (the publisher keeps no fixed time), carries time_tentative: true; past its time with no actual it reads passed, but the number may still be to come. Each row's status is due (it has not happened yet), printed (the actual is on the row), passed (its time has gone and the row shows no actual: a number not captured yet, or an event that carries none, like a speech or a holiday) or delayed. detail=full adds to each row, where they apply: id (one per scheduled release; a release moved to another day gets a new id), series (one key for the same indicator every month), currency, period (the month or day the number reports on), revised (the revised previous), forecast_value, previous_value, actual_value and revised_value (the numbers, all four in the one scale the row states), scale (K, M, B or T: multiply by a thousand, a million, a billion or a trillion; absent means the numbers stand as they are), unit (% for a percentage, otherwise as the release states it) and actual_at (when Helious captured the print, UTC). A key that does not apply is left out, never null, and a number is left out when the row's text does not settle its scale. On a held row the actual, the revised previous, their numbers and actual_at are all withheld until reveal_at. A detail value other than compact or full is refused with 400 unknown_detail.

        Args:
            days_back: Days of already-printed events to include.
            days_ahead: Days ahead to include.
            country: Two-letter country or bloc: US, EU, GB, JP or DE. UK and EMU are read as GB and EU. Empty means all five.
            limit: Most events to return: up to 500, or up to 2000 with detail=full. When data.matched is larger than data.shown the page was cut; raise limit or narrow the window.
            detail: full adds the fields a program needs to each row: id, series, currency, period, revised, forecast_value, previous_value, actual_value, revised_value, scale, unit and actual_at. Left out, each row is the compact one.
            extended: 1 adds the extended calendar: the low-importance rows of the euro area, the UK, Japan and Germany. Each such row carries extended: true; detail=full adds its id, series, currency, period, numbers, scale and unit exactly as for a main-calendar row. These are calendar-only rows: schedule, forecast, previous and the actual, read every few seconds around the release time and every five minutes otherwise, and pushed on the stream when they change. They have no sigma score and no direct capture lane, so an actual can arrive a minute or more after a main-calendar row's would. The extended calendar holds the last three days and the next thirty, whatever days_back asks for. Prints follow the plan's hold like every other row. A public holiday on it is a row of type holiday, dated on its civil day at 12:00 UTC like the main calendar's own holidays. For a minute or two after a restart, and for longer only while the calendar's source is not answering, an instance may not hold the extended calendar yet: the request is then refused with 503, code extended_loading and a Retry-After header, and nothing is charged; the same request without extended answers at once. Any other value is refused with 400, code unknown_extended.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/calendar
        """
        params = _clean({"days_back": days_back, "days_ahead": days_ahead, "country": country, "limit": limit, "detail": detail, "extended": extended, "fresh": fresh})
        return await self._request("GET", "/v1/calendar", params=params)

    async def calendar_history(self, event: str, *, country: str | None = None, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """One release's consensus record.

        One release's consensus record, newest first: for each past print the consensus that stood, the first actual, the previous and the revised prior, with its surprise. Helious holds this record for every numeric release on its calendar for the US, the euro area, the UK, Japan and Germany, as far back as your plan's history window reads (12 months on Starter, 24 on Pro, 10 years on Ultimate). These rows are held, not captured: Helious's own captured first prints are the prints on /v1/series/{slug}. The rows follow your plan's history window (1 day keyless, none on Free, 12 months Starter, 24 months Pro, 10 years Ultimate), at most 520 rows a call. data carries event (name, country, slug where the release has a /v1/series hub, canon, unit, scale), rows, count and since (where this answer's window starts). Where the record runs past your window, meta.clamped is true and plan_limit names the plan that reads further back; where no plan reads further, record_start says so. On the free tiers a print younger than 60 minutes is left out until the hour passes. A release dated ahead is on /v1/calendar, not here.

        Args:
            event: The release: a /v1/series slug like cpi, a release name as the calendar prints it like Consumer Price Index (MoM), or that name with its country prefix like GB: Retail Sales (MoM).
            country: US, EU, GB, JP or DE. Narrows a name several countries share.
            since: The oldest release date to include, never earlier than your plan's window.
            limit: Most rows to return, newest first.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/calendar/history
        """
        params = _clean({"event": event, "country": country, "since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/calendar/history", params=params)

    async def inflation(self, *, measures: str | None = None, history: bool | None = None, window: int | None = None, fresh: bool | None = None) -> Envelope:
        """Every US inflation measure with all four windows worked out.

        Headline and core CPI and PCE, supercore, the trimmed means, the median, the sticky and flexible splits, the CPI components, and what markets expect next. Each measure returns its year-over-year reading plus 1, 3 and 6-month annualised, so no caller has to annualise anything itself. Also reports which parts of the basket are driving the headline rate over the last year. The latest reading answers on every tier, including keyless, because it is a single published figure. For the first 60 minutes after a print that feeds this board, Sample and Free get the board without it, and `held_until` says when it joins. The monthly HISTORY behind it follows your plan's window (none on a free key, 12 months Starter, 24 months Pro, 10 years Ultimate); a call that hits the window still returns the newest month and adds a `plan_limit` block naming the month it reached back to (on Ultimate, the deepest window, a `record_start` block instead: no plan reads further back).

        Args:
            measures: Comma-separated measure keys, such as core_cpi,core_pce. Omit for all.
            history: Add the monthly series for each measure returned, back as far as your plan's history window allows.
            window: Months of history to include when history is true.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/inflation
        """
        params = _clean({"measures": measures, "history": history, "window": window, "fresh": fresh})
        return await self._request("GET", "/v1/inflation", params=params)

    async def jobs(self, *, measures: str | None = None, history: bool | None = None, window: int | None = None, fresh: bool | None = None) -> Envelope:
        """Every US employment measure with all four windows worked out.

        Total nonfarm payrolls split into private and government, the ten private supersectors, federal, state and local government, ADP's own private count by sector, initial and continuing jobless claims, and JOLTS openings, hires, quits and layoffs including openings by sector. Each measure returns its monthly change plus 3, 6 and 12-month windows, in THOUSANDS (jobs for payrolls and ADP, people for claims and JOLTS hires, quits and layoffs, openings for JOLTS openings; claims are monthly averages of the weekly figure), so no caller has to difference anything itself. A measure whose newest month is the first print taken from the wire carries `provisional: true` until the full report is on the board. Also reports which sectors drove the headline change, and those parts sum to it exactly because they are counts of people rather than weighted index numbers. Percentages such as the unemployment, participation and quits rates ride in a separate `standing` block, because a percentage and a count cannot share an axis. The latest reading answers on every tier, including keyless, because it is a single published figure. For the first 60 minutes after a print that feeds this board, Sample and Free get the board without it, and `held_until` says when it joins. The monthly HISTORY behind it follows your plan's window (none on a free key, 12 months Starter, 24 months Pro, 10 years Ultimate); a call that hits the window still returns the newest month and adds a `plan_limit` block naming the month it reached back to (on Ultimate, the deepest window, a `record_start` block instead: no plan reads further back).

        Args:
            measures: Comma-separated measure keys, such as payrolls,edhealth,openings. Omit for all.
            history: Add the monthly series for each measure returned, back as far as your plan's history window allows.
            window: Months of history to include when history is true.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/jobs
        """
        params = _clean({"measures": measures, "history": history, "window": window, "fresh": fresh})
        return await self._request("GET", "/v1/jobs", params=params)

    async def series_list(self, *, fresh: bool | None = None) -> Envelope:
        """All tracked economic series (v1 envelope).

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/series
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", "/v1/series", params=params)

    async def series(self, slug: str, *, fresh: bool | None = None) -> Envelope:
        """One economic series with history (v1 envelope).

        official_history is the published table of values: the newest 36 observations on every plan, and beyond them every observation inside your plan's history window (10 years on Ultimate). consensus_history is the consensus record Helious holds for the release: rows (ConsensusRow, newest first, the same shape as /v1/calendar/history) inside your plan's history window, at most 520, count, clamped (true when the plan's window withheld older rows, which a deeper plan reads) and a note. These rows are held, not captured; prints carries Helious's own captured first prints. Where the record runs past your window, the plan_limit wall counts its first day.

        Args:
            slug: required.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/series/{slug}
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", f"/v1/series/{_seg(slug)}", params=params)

    async def earnings(self, *, symbol: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Mega-cap earnings dates and EPS.

        When a US mega-cap reports, whether that date is confirmed or still an estimate, whether it prints before the open or after the close, the consensus EPS, and once it lands the reported EPS with its beat or miss. Pass symbol for one name.

        Args:
            symbol: One or more tickers, comma separated, like AAPL. Empty returns every name tracked.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/earnings
        """
        params = _clean({"symbol": symbol, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/earnings", params=params)

    async def feed(self, *, q: str | None = None, categories: str | None = None, kind: str | None = None, topics: str | None = None, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """The Helious feed: posts and wire headlines, with their scores.

        The Helious feed, newest first. Three kinds of item, told apart by `kind`. A post (kind post) is what Helious publishes: economic releases with their surprise, auction results, board updates, the daily brief, FOMC minutes and live squawk lines. A headline (kind headline) is a wire headline: breaking news, geopolitics, official statements, central bank speakers, bank and business notes. Every item has a stable id for duplicate detection and two score channels on a -10 to +10 scale: score and direction for bonds, equity_score and equity_direction for stocks. One story can be bullish for bonds and bearish for stocks (weak tech earnings: shares fall, money moves into Treasuries), so filter on the channel you trade. topic says what the item is about, and it is the code the Helious terminal prints on the row (equities, bonds, cb, geo, data, chatter); category says only which lane it came in on, so a stock story off the news wire has category news and topic equities. Most items carry helious_read, Helious's plain-English line on why it matters. A headline also carries carried_at (when it crossed the Helious wire; created_at is the story's own timestamp) and thread_id, a URL-free hash that stays the same when a story is retitled, so a collector can see one story twice. No headline carries a link or an image. A research item (kind research) is a licensed sell-side research note the Helious desk read whole: its title, the house whose view it is (house, the attribution the licence asks for), the two score channels, carried_at, and the desk's digest in digest (summary, what is new, key findings, lean and confidence, quotes verified against the note); never the note's own text or link. The digest is the house's call read by the desk, not Helious's own view; credit the house named in house when you quote it. Depth follows your plan: 1 day with no key, none with a free account key, 12 months on Starter, 24 months on Pro, 10 years on Ultimate. That depth is the permanent posts (releases, auctions, desk posts, the brief, the minutes). Headlines are kept 7 days whatever the plan (official statements and Fed speakers 400 days), and so are squawk lines and the board lanes. Both kinds are delayed 60 minutes on the keyless and free tiers and live from Starter up: a post is held 60 minutes from created_at, a headline or a research item 60 minutes from the later of created_at and carried_at, so each is held at least a full hour from the moment it crossed the wire. q filters by word; categories narrows to chosen lanes (a category that does not exist is a 400 listing every name); kind narrows to headline, post or research; topics narrows to what items are about, matching the topic or the secondary topic (topics=equities finds every stock story, categories=equities only the equities lane). since moves the window's start later (a date or an ISO 8601 time; never earlier than your plan's depth, and meta.since says where the window started). q reads at most its first 8 distinct words. Every filter searches the whole window, and data.matched counts every match.

        Args:
            q: optional.
            categories: Comma-separated lanes. Post lanes: release, auction, desk, brief, narrative, volboard, corr, fx, hormuz, squawk, live_event, minutes. Headline lanes: news, geo, bank, official, fed_speak, equities. Research lane: research. Empty means all.
            kind: headline for the wire headlines, post for the posts the desk writes, research for the licensed research notes the desk digests. Empty means all three.
            topics: Comma-separated topics: what an item is about, the code the Helious terminal prints on the row. equities (EQ), bonds (BONDS), cb (central banks), geo (geopolitics), data (macro prints), chatter (political and market voices), desk and narrative (Helious's own cards), and energy and fx, which are only ever a secondary topic. An item matches on its topic or its secondary topic, as the terminal's tabs do: bonds also finds a Fed story whose secondary topic is bonds. A topic that does not exist is a 400 listing every name. Empty means all.
            since: Only items published at or after this date or ISO 8601 time (created_at). A time with no offset is read as UTC. It can move the window's start later, never earlier than your plan's history depth; meta.since says where the window started. When it asks for more than your plan holds and older items exist, meta.clamped is true and plan_limit says what a deeper plan reaches; when no plan reads further back than your window already does, meta.clamped is false and record_start says the first day any plan reads. Empty, or a value that is not a date or time, means the whole window, as on every /v1 endpoint that takes since.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/feed
        """
        params = _clean({"q": q, "categories": categories, "kind": kind, "topics": topics, "since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/feed", params=params)

    async def fx_board(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """FX momentum board: newest reading and history.

        Seven major currencies scored against the basket. current is the newest board; history is past boards back to since, within your plan's depth. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/fx
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/fx", params=params)

    async def vol_board(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Implied volatility board: newest reading and history.

        VIX and the other vol gauges with their one-year percentile. Same shape as /v1/fx, plus data.implied_move: the implied-move board (the /v1/implied-move payload) on the same market axis. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/vol
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/vol", params=params)

    async def implied_move(self, *, fresh: bool | None = None) -> Envelope:
        """Implied move: the one-day range the volatility indices price.

        MOVE / sqrt(252) as a basis-point day on each Treasury yield (2, 5, 10, 30-year) with the range it puts around the yield, and as ticks and dollars on ZT, ZF, ZN, TN, ZB and UB through an approximate duration per contract; VIX on SPY and VXN on QQQ in percent and points; VVIX as the VIX's own day; and used_pct, how much of each implied move today has used. Computed on every quote poll from the same board the terminal shows. Live on Pro and Ultimate; Free, Squawk and Starter get the hour-old board for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/implied-move
        """
        params = _clean({"fresh": fresh})
        return await self._request("GET", "/v1/implied-move", params=params)

    async def correlations(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Cross-asset correlation matrix: newest reading and history.

        Stocks, bonds, the dollar, gold and oil over 30 to 120 day windows. Same shape as /v1/fx. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/correlations
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/correlations", params=params)

    async def imbalance(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """Helious market imbalance: market-on-open and market-on-close reads.

        Net dollar imbalance into the opening and closing auctions (shares not paired at the reference price, times the stock's previous close, buys less sells) over every NYSE listed company (nyse) and the S&P 500 names the feed carries (spx, coverage stated in the read), with the ten largest single names to buy and to sell, the paired volume and a plain-English read; `tiers` gives each basket's cut-offs in USD (below `small_below_usd` reads small, from `large_from_usd` large). Reads land at 9:28 and 9:29 ET for the open and 15:50, 15:55 and 15:58 ET for the close (three hours earlier for the close on a 1pm early close, none on an exchange holiday; `schedule` gives today's and the next session's moments in UTC); `open` and `close` carry the newest read of each, `reads` the ones behind them. Every read is stored, so `since` reaches back through the plan's history window. Helious calculates every figure itself from each listing's own auction print. Nasdaq-listed names are not on the feed. Live on Pro and Ultimate; Free, Squawk and Starter get each read the moment its auction prints (9:30 ET for the open, 4:00 PM ET for the close) for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/imbalance
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/imbalance", params=params)

    async def imbalance_for(self, symbol: str, *, date: str | None = None, fresh: bool | None = None) -> Envelope:
        """One name's auction imbalance prints in one session.

        Every read of the open and the close for one symbol, newest first: side, shares, price (the previous close the print is marked at), dollars, paired shares and the exchange's clearing price. The newest session by default; date=YYYY-MM-DD reads any stored session inside the plan's history window. Covers every NYSE main-board listing, companies and the NYSE-listed ETFs; a Nasdaq or NYSE Arca listing (SPY, QQQ) answers on_feed=false. Same plan rules as /v1/imbalance: on Free, Squawk and Starter each read opens when its auction prints.

        Args:
            symbol: required.
            date: An ET session date, YYYY-MM-DD. Empty reads the newest session.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/imbalance/{symbol}
        """
        params = _clean({"date": date, "fresh": fresh})
        return await self._request("GET", f"/v1/imbalance/{_seg(symbol)}", params=params)

    async def momentum_score(self, *, since: str | None = None, limit: int | None = None, fresh: bool | None = None) -> Envelope:
        """The Helious momentum score: newest reading and history.

        Helious's own gauge of the session, bonds and equities each on a -10 to +10 scale (positive bullish for that asset, negative bearish), with a 0 to 100 strength and the desk's signal label, plus the quarter-hour history. It is the momentum score the Helious terminal shows: a blend of the scored headlines and the live tape, recomputed as either moves, a reading of the desk and never a market fact or a forecast. Same shape as /v1/fx. Live on Pro and Ultimate; Free, Squawk and Starter get the reading 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers. The stream pushes the same reading as {type:'score'} when it moves.

        Args:
            since: optional.
            limit: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/score
        """
        params = _clean({"since": since, "limit": limit, "fresh": fresh})
        return await self._request("GET", "/v1/score", params=params)

    async def nasdaq100(self, *, limit: int | None = None, symbol: str | None = None, fresh: bool | None = None) -> Envelope:
        """The NASDAQ-100, ranked best to worst on the session.

        Every NASDAQ-100 stock with price, change, sector and rank, sorted by the session's move. Live on Pro and Ultimate; Free, Squawk and Starter get the board 60 minutes behind for 1 credit and live for 5 with fresh=1; without a key the upgrade steps come instead of numbers. limit trims the list; the laggard rides along so the bottom of the board is visible even on a short slice. Pass symbol to ask about one company instead of the whole board.

        Args:
            limit: optional.
            symbol: One or more NASDAQ-100 tickers, comma separated, like AAPL. Returns that name's price, session move and rank on the board. Empty returns the whole ranked board.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/nasdaq100
        """
        params = _clean({"limit": limit, "symbol": symbol, "fresh": fresh})
        return await self._request("GET", "/v1/nasdaq100", params=params)

    async def hormuz_transits(self, *, days: int | None = None, fresh: bool | None = None) -> Envelope:
        """Strait of Hormuz transits per day.

        Ships through the strait per day, split tanker and cargo, measured by Helious from live ship tracking. `data.daily_crossings` adds the newest full day, today so far and a 7-day mean from a daily crossings count refreshed every 30 minutes: a wider count than the measured `days` rows, never compared to the pre-crisis norm. Its own `days` are Helious's stored daily record, as deep as your plan allows, and `vs_weekly_record` gives how many times the weekly record it ran over the same days.

        Args:
            days: optional.
            fresh: Not on Pro or Ultimate? Add fresh=1 to this request and this one call answers live (news, prints, auctions, boards and prices at the live instant) for 5 credits. Left out, Free, Squawk and Starter get the answer 60 minutes behind for 1 credit. With fewer than 5 credits left the live call is refused with out_of_credits and nothing is charged; the same call without the flag still answers for 1. Accepted and free on Pro and Ultimate, where the view is already live. Ignored without a key: a free account key has the flag. Over MCP the same flag is fresh: true in the tool's arguments.

        GET /v1/hormuz
        """
        params = _clean({"days": days, "fresh": fresh})
        return await self._request("GET", "/v1/hormuz", params=params)

    async def ask(self, question: str, *, thread_id: str | None = None, tz: str | None = None) -> Envelope:
        """Ask Helious on the API: one typed question, Pro and Ultimate.

        The terminal's assistant, the same engine and the same credit wallet. Pro and Ultimate only: every other plan receives the upgrade steps in the normal envelope and spends nothing. Send a JSON body with question and, to continue a conversation, the thread_id an earlier answer returned. The default answer is one JSON envelope: the answer's first paragraph as the summary, then answer, thread_id, the sources it read, any charts and what was charged (also in meta and the X-Credits-Charged and X-Credits-Remaining headers). With stream=1 (or Accept: text/event-stream) the answer streams as the terminal's server-sent events: meta, thinking, delta, chart, sources, done, or wall, refused, error. The delta events are the draft as it is written; the text in done is the answer, with any words the draft dropped left out, and done carries credits_charged. A question costs 10 credits on Pro and nothing on Ultimate, which has a fair use of 100 questions a day shared with the terminal; at most 4 a minute on every plan. A refusal, a wall, an error and a JSON caller that hangs up before the answer is complete cost nothing.

        Args:
            question: required.
            thread_id: optional.
            tz: An IANA zone for the clocks in the answer.

        POST /v1/ask
        """
        body = _body({"question": question, "thread_id": thread_id, "tz": tz})
        params = _clean({})
        return await self._request("POST", "/v1/ask", params=params, json=body, slow=True)

    async def squawk(self, *, limit: int | None = None) -> Envelope:
        """The spoken squawk: the lines read on air, with the clip to play.

        The lines the Helious desk read on air in the last 24 hours, newest first, each with its id, kind, the words, the clock, and audio_url while the clip's audio lives (about 15 minutes after it airs). Pro and Ultimate only, included in the plan like the stream, so it spends no credit; every other plan receives the upgrade steps in the normal envelope. The live push is the stream's {type:'squawk'} message (id, kind, text, at, url, expires_at, audio_until: expires_at is how long the line is news, audio_until how long the clip is held). The transcribed live events are a different thing, at /api/squawk/sessions.

        Args:
            limit: optional.

        GET /v1/squawk
        """
        params = _clean({"limit": limit})
        return await self._request("GET", "/v1/squawk", params=params)

    async def squawk_clip(self, clip_id: str) -> bytes:
        """One squawk clip as MP3.

        The clip for one line, by the id GET /v1/squawk or the stream's squawk message carried, as audio/mpeg. Pro and Ultimate only, on a key or an OAuth token; 403 with the upgrade steps in the body below those plans, 404 once the clip has expired. Nothing is charged.

        Args:
            clip_id: required.

        GET /v1/squawk/clip/{clip_id}
        """
        return await self._request_bytes("GET", f"/v1/squawk/clip/{_seg(clip_id)}", params=_clean({}))
