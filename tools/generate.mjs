// Generates the Helious client libraries from the public OpenAPI file.
//
//   node generate.mjs <openapi.json> <out-python-dir> <out-ts-dir>
//
// One table of endpoints drives both outputs, so the Python and TypeScript
// clients always expose the same methods with the same parameters. Responses
// are the documented envelope (summary, source, data, meta); the data part is
// left untyped on purpose: the API documents it per endpoint, and a wrong
// static type would be worse than none.
//
// The version of each client is read from its own packaging file
// (pyproject.toml, package.json), so there is one place to bump.

import fs from "node:fs";
import path from "node:path";

const [specPath, pyOut, tsOut] = process.argv.slice(2);
if (!specPath || !pyOut || !tsOut) {
  console.error("usage: node generate.mjs <openapi.json> <out-python-dir> <out-ts-dir>");
  process.exit(2);
}
const spec = JSON.parse(fs.readFileSync(specPath, "utf8"));
const BASE = "https://api.helious.io";

function readVersion(file, pattern, fallback) {
  try {
    const m = fs.readFileSync(file, "utf8").match(pattern);
    if (m) return m[1];
  } catch {}
  return fallback;
}
const PY_VERSION = readVersion(path.join(pyOut, "pyproject.toml"), /^version\s*=\s*"([^"]+)"/m, null);
const TS_VERSION = readVersion(path.join(tsOut, "package.json"), /"version"\s*:\s*"([^"]+)"/, null);
if (!PY_VERSION || !TS_VERSION) {
  console.error("cannot read the version: pyproject.toml must be in the Python output dir and package.json in the TypeScript one");
  process.exit(1);
}

// path -> method name, in the order the docs present them.
const NAMES = {
  "GET /v1/me": "me",
  "GET /v1/access": "access",
  "GET /v1/build-plan": "build_plan",
  "GET /v1/context": "market_context",
  "GET /v1/rates": "rates",
  "GET /v1/treasury": "treasury_curve",
  "GET /v1/curve": "curve_regime",
  "GET /v1/yields": "yields",
  "GET /v1/rate-odds": "rate_odds",
  "GET /v1/rate-path": "rate_path",
  "GET /v1/auctions": "auctions",
  "GET /v1/treasury-issuance": "treasury_issuance",
  "GET /v1/calendar": "calendar",
  "GET /v1/calendar/history": "calendar_history",
  "GET /v1/inflation": "inflation",
  "GET /v1/jobs": "jobs",
  "GET /v1/series": "series_list",
  "GET /v1/series/{slug}": "series",
  "GET /v1/earnings": "earnings",
  "GET /v1/feed": "feed",
  "GET /v1/fx": "fx_board",
  "GET /v1/vol": "vol_board",
  "GET /v1/implied-move": "implied_move",
  "GET /v1/correlations": "correlations",
  "GET /v1/imbalance": "imbalance",
  "GET /v1/imbalance/{symbol}": "imbalance_for",
  "GET /v1/score": "momentum_score",
  "GET /v1/nasdaq100": "nasdaq100",
  "GET /v1/hormuz": "hormuz_transits",
  "POST /v1/ask": "ask",
  "GET /v1/squawk": "squawk",
  "GET /v1/squawk/clip/{clip_id}": "squawk_clip",
};

// Body fields the clients do not expose. `stream` switches /v1/ask to
// server-sent events, which a JSON client cannot read.
const HIDDEN_BODY_FIELDS = { "POST /v1/ask": new Set(["stream"]) };

// Methods that get a long read timeout: Ask Helious answers after the model finishes.
const SLOW = new Set(["POST /v1/ask"]);

const PY_KEYWORDS = new Set(["False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del", "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while", "with", "yield", "body", "params", "self"]);

function resolve(obj) {
  if (obj && obj.$ref) {
    const parts = obj.$ref.replace(/^#\//, "").split("/");
    let cur = spec;
    for (const p of parts) cur = cur[p];
    return cur;
  }
  return obj;
}

function snakeToCamel(s) {
  return s.replace(/_([a-z0-9])/g, (_, c) => c.toUpperCase());
}

function pyIdent(name) {
  let id = name.replace(/[^A-Za-z0-9_]/g, "_");
  if (/^[0-9]/.test(id)) id = "_" + id;
  if (PY_KEYWORDS.has(id)) id += "_";
  return id;
}

function tsIdent(name) {
  let id = snakeToCamel(name.replace(/[^A-Za-z0-9_]/g, "_"));
  if (/^[0-9]/.test(id)) id = "_" + id;
  return id;
}

// Every /v1 path in the spec must be in the table, so a new endpoint cannot be skipped silently.
const specKeys = [];
for (const [p, methods] of Object.entries(spec.paths)) {
  if (!p.startsWith("/v1/")) continue;
  for (const verb of Object.keys(methods)) if (["get", "post", "put", "delete", "patch"].includes(verb)) specKeys.push(`${verb.toUpperCase()} ${p}`);
}
const missing = specKeys.filter((k) => !NAMES[k]);
if (missing.length) {
  console.error("spec has /v1 operations the name table does not know:\n  " + missing.join("\n  "));
  process.exit(1);
}

const endpoints = [];
for (const [key, name] of Object.entries(NAMES)) {
  const [verb, p] = key.split(" ");
  const op = spec.paths[p]?.[verb.toLowerCase()];
  if (!op) {
    console.error(`spec has no ${key}; the name table is stale`);
    process.exit(1);
  }
  const pathParams = [];
  const queryParams = [];
  for (const raw of op.parameters || []) {
    const prm = resolve(raw);
    if (!prm || !prm.name) continue;
    if (prm.in !== "path" && prm.in !== "query") continue; // headers and cookies are not method arguments
    const entry = {
      name: prm.name,
      type: prm.schema?.type || "string",
      required: !!prm.required,
      description: (prm.description || "").replace(/\s+/g, " ").trim(),
    };
    (prm.in === "path" ? pathParams : queryParams).push(entry);
  }
  let body = null;
  if (op.requestBody) {
    const schema = resolve(op.requestBody.content?.["application/json"]?.schema);
    if (schema) {
      const hidden = HIDDEN_BODY_FIELDS[key] || new Set();
      body = Object.entries(schema.properties || {})
        .filter(([n]) => !hidden.has(n))
        .map(([n, s]) => ({
          name: n,
          type: s.type || "string",
          required: (schema.required || []).includes(n),
          description: (s.description || "").replace(/\s+/g, " ").trim(),
        }));
    }
  }
  if (body) {
    // A query parameter the body also carries (or that is hidden) is not exposed twice.
    const bodyNames = new Set([...body.map((b) => b.name), ...(HIDDEN_BODY_FIELDS[key] || [])]);
    for (let i = queryParams.length - 1; i >= 0; i--) if (bodyNames.has(queryParams[i].name)) queryParams.splice(i, 1);
  }
  const ok = op.responses?.["200"];
  const binary = !!ok?.content?.["audio/mpeg"];
  endpoints.push({
    key,
    verb,
    path: p,
    name,
    summary: (op.summary || "").trim(),
    description: (op.description || "").replace(/\s+/g, " ").trim(),
    tag: (op.tags || [])[0] || "",
    pathParams,
    queryParams,
    body,
    binary,
    slow: SLOW.has(key),
  });
}

const PY_TYPES = { string: "str", integer: "int", boolean: "bool", number: "float" };
const TS_TYPES = { string: "string", integer: "number", boolean: "boolean", number: "number" };

// ------------------------------------------------------------------- Python

function pyText(s) {
  return s.replace(/\\/g, "\\\\").replace(/"""/g, '\\"\\"\\"');
}

function pyDoc(e) {
  const lines = [pyText(e.summary) + "."];
  if (e.description) lines.push("", pyText(e.description));
  const params = [...e.pathParams, ...e.queryParams, ...(e.body || [])];
  if (params.length) {
    lines.push("", "Args:");
    for (const q of params) {
      lines.push(`    ${pyIdent(q.name)}: ${pyText(q.description || (q.required ? "required." : "optional."))}`);
    }
  }
  lines.push("", `${e.verb} ${e.path}`);
  return lines.map((l) => (l ? "        " + l : "")).join("\n");
}

function pyMethod(e, isAsync) {
  const aw = isAsync ? "await " : "";
  const df = isAsync ? "async def" : "def";
  const sig = ["self"];
  for (const p of e.pathParams) sig.push(`${pyIdent(p.name)}: ${PY_TYPES[p.type] || "str"}`);
  const opt = [...e.queryParams, ...(e.body || [])];
  const requiredBody = opt.filter((q) => q.required);
  const optional = opt.filter((q) => !q.required);
  for (const q of requiredBody) sig.push(`${pyIdent(q.name)}: ${PY_TYPES[q.type] || "str"}`);
  if (optional.length) sig.push("*");
  for (const q of optional) sig.push(`${pyIdent(q.name)}: ${PY_TYPES[q.type] || "str"} | None = None`);
  let pathExpr = JSON.stringify(e.path);
  if (e.pathParams.length) {
    pathExpr = "f" + JSON.stringify(e.path).replace(/\{(\w+)\}/g, (_, n) => `{_seg(${pyIdent(n)})}`);
  }
  const q = e.queryParams.map((x) => `${JSON.stringify(x.name)}: ${pyIdent(x.name)}`).join(", ");
  const slow = e.slow ? ", slow=True" : "";
  const lines = [];
  lines.push(`    ${df} ${e.name}(${sig.join(", ")}) -> ${e.binary ? "bytes" : "Envelope"}:`);
  lines.push(`        """${pyDoc(e).trimStart()}`);
  lines.push(`        """`);
  if (e.body) {
    lines.push(`        body = _body({${e.body.map((b) => `${JSON.stringify(b.name)}: ${pyIdent(b.name)}`).join(", ")}})`);
    lines.push(`        params = _clean({${q}})`);
    lines.push(`        return ${aw}self._request("${e.verb}", ${pathExpr}, params=params, json=body${slow})`);
  } else if (e.binary) {
    lines.push(`        return ${aw}self._request_bytes("${e.verb}", ${pathExpr}, params=_clean({${q}}))`);
  } else {
    lines.push(`        params = _clean({${q}})`);
    lines.push(`        return ${aw}self._request("${e.verb}", ${pathExpr}, params=params${slow})`);
  }
  return lines.join("\n");
}

const pyHeader = `"""Helious API client.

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

__version__ = "${PY_VERSION}"
__all__ = ["Helious", "AsyncHelious", "Envelope", "Source", "HeliousError"]

DEFAULT_BASE_URL = "${BASE}"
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

`;

const pyAsyncHeader = `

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

`;

let py = pyHeader;
py += endpoints.map((e) => pyMethod(e, false)).join("\n\n") + "\n";
py += pyAsyncHeader;
py += endpoints.map((e) => pyMethod(e, true)).join("\n\n") + "\n";

fs.mkdirSync(path.join(pyOut, "helious"), { recursive: true });
fs.writeFileSync(path.join(pyOut, "helious", "__init__.py"), py);
fs.writeFileSync(path.join(pyOut, "helious", "py.typed"), "");

// ---------------------------------------------------------------- TypeScript

function tsText(s) {
  return s.replace(/\*\//g, "*\\/");
}

// A method with no path argument whose one required parameter is a string also
// takes that string on its own: calendarHistory("cpi") as well as
// calendarHistory({ event: "cpi" }), the way the Python client takes it.
function tsShorthand(e) {
  if (e.pathParams.length) return null;
  const req = [...e.queryParams, ...(e.body || [])].filter((q) => q.required);
  return req.length === 1 && (req[0].type || "string") === "string" ? req[0] : null;
}

function tsDoc(e, indent = "  ") {
  const lines = [tsText(e.summary) + "."];
  if (e.description) lines.push("", tsText(e.description));
  const params = [...e.pathParams, ...e.queryParams, ...(e.body || [])];
  if (params.length) {
    lines.push("");
    for (const p of e.pathParams) lines.push(`@param ${tsIdent(p.name)} ${tsText(p.description || "required.")}`);
    if (e.queryParams.length || (e.body && e.body.length)) {
      const short = tsShorthand(e);
      lines.push(`@param params ${[...e.queryParams, ...(e.body || [])].map((q) => tsIdent(q.name)).join(", ")}${short ? ` (or ${tsIdent(short.name)} alone, as a string)` : ""}`);
    }
  }
  lines.push("", `${e.verb} ${e.path}`);
  return `${indent}/**\n` + lines.map((l) => `${indent} *${l ? " " + l : ""}`).join("\n") + `\n${indent} */`;
}

function tsMethod(e) {
  const pathArgs = e.pathParams.map((p) => `${tsIdent(p.name)}: ${TS_TYPES[p.type] || "string"}`);
  const opt = [...e.queryParams, ...(e.body || [])];
  const typeName = e.name.split("_").map((s) => s[0].toUpperCase() + s.slice(1)).join("") + "Params";
  const hasOpts = opt.length > 0;
  const allOptional = opt.every((q) => !q.required);
  const sig = [...pathArgs];
  const short = tsShorthand(e);
  if (hasOpts) sig.push(`params${allOptional ? "?" : ""}: ${typeName}${short ? " | string" : ""}`);
  const ret = e.binary ? "Promise<ArrayBuffer>" : "Promise<Envelope>";
  let pathExpr = JSON.stringify(e.path);
  if (e.pathParams.length) pathExpr = "`" + e.path.replace(/\{(\w+)\}/g, (_, n) => "${seg(" + tsIdent(n) + ")}") + "`";
  // Each method reads its options through readParams: the camelCase key, else the
  // API's own snake_case name (days_ahead, as the REST docs, the Python client and
  // the MCP tools spell it), and any other key is refused before a request is sent.
  const keyMap = opt.map((q) => `${tsIdent(q.name)}: ${JSON.stringify(q.name)}`).join(", ");
  const reqList = opt.filter((q) => q.required).map((q) => JSON.stringify(tsIdent(q.name))).join(", ");
  const readArgs = [JSON.stringify(tsIdent(e.name)), "params", `{ ${keyMap} }`, `[${reqList}]`];
  if (short) readArgs.push(JSON.stringify(tsIdent(short.name)));
  const qMap = e.queryParams.map((q) => `${JSON.stringify(q.name)}: p.${tsIdent(q.name)}`).join(", ");
  const slow = e.slow ? ", slow: true" : "";
  const lines = [];
  if (hasOpts) {
    lines.push(`export interface ${typeName} {`);
    for (const q of opt) {
      if (q.description) lines.push(`  /** ${tsText(q.description)} */`);
      lines.push(`  ${tsIdent(q.name)}${q.required ? "" : "?"}: ${TS_TYPES[q.type] || "string"};`);
    }
    lines.push("}", "");
  }
  const method = [];
  method.push(tsDoc(e));
  method.push(`  ${hasOpts ? "async " : ""}${tsIdent(e.name)}(${sig.join(", ")}): ${ret} {`);
  if (hasOpts) method.push(`    const p = readParams(${readArgs.join(", ")});`);
  if (e.body) {
    const bMap = e.body.map((b) => `${JSON.stringify(b.name)}: p.${tsIdent(b.name)}`).join(", ");
    method.push(`    return this.request("${e.verb}", ${pathExpr}, { query: clean({ ${qMap} }), body: cleanBody({ ${bMap} })${slow} });`);
  } else if (e.binary) {
    method.push(`    return this.requestBytes("${e.verb}", ${pathExpr}, clean({ ${qMap} }));`);
  } else {
    method.push(`    return this.request("${e.verb}", ${pathExpr}, { query: clean({ ${qMap} })${slow} });`);
  }
  method.push("  }");
  return { iface: lines.join("\n"), method: method.join("\n") };
}

const tsParts = endpoints.map(tsMethod);

const ts = `/**
 * Helious API client.
 *
 * US Treasury auction results with the tail, economic releases scored against
 * forecast, the yield curve and its regime, the economic calendar, Fed odds and
 * the Helious news wire, from https://api.helious.io.
 *
 *     import { Helious } from "helious-api";
 *
 *     const client = new Helious();            // reads HELIOUS_API_KEY, or works keyless
 *     const r = await client.auctions({ tenor: "10y", limit: 3 });
 *     console.log(r.summary);                  // one sentence with the numbers in it
 *     console.log(r.source.url);               // the page to credit
 *     const rows = r.data.auctions;            // the raw data, documented per endpoint
 *
 * Every method resolves to the API's envelope: summary (the answer as a
 * sentence), source (who to credit and the page to link), data (the raw
 * payload) and meta. A plan wall is not an error: the call resolves with
 * data.locked set and next_step saying what the plan would need. A non-2xx
 * answer rejects with HeliousError carrying the HTTP status and the API's
 * error code; a timeout rejects with HeliousError code "timeout". A network
 * failure rejects with the error the runtime's fetch threw (a TypeError in
 * Node). An option the method does not take throws a TypeError before any
 * request; options read as camelCase (daysAhead) or the API's snake_case
 * (days_ahead).
 *
 * Retries: GET requests are retried twice on a network failure or a
 * 502/503/504, unless the server asks for a longer wait. POST requests (Ask
 * Helious) are never re-sent, because a question is charged when it is
 * answered.
 *
 * This file is generated from the public OpenAPI document by
 * tools/generate.mjs in the repository. Edit the generator, not this file.
 */

export const VERSION = "${TS_VERSION}";
export const DEFAULT_BASE_URL = "${BASE}";
export const DEFAULT_TIMEOUT_MS = 30000;
export const SLOW_TIMEOUT_MS = 120000;

export interface Source {
  name: string;
  url: string;
  cite_as?: string;
  attribution?: string;
  live?: string;
  [key: string]: unknown;
}

export interface Envelope<T = any> {
  /** The answer as a sentence, with the numbers in it. */
  summary: string;
  /** Who to credit and the page to link. */
  source: Source;
  /** The raw payload, documented per endpoint at helious.io/developers. On a plan wall it carries locked: true and next_step. */
  data: T;
  meta?: Record<string, unknown>;
  plan_limit?: unknown;
  record_start?: unknown;
  [key: string]: unknown;
}

/** True when the plan does not reach this answer. */
export function isLocked(r: Envelope): boolean {
  return !!(r && r.data && typeof r.data === "object" && (r.data as any).locked);
}

/**
 * A non-2xx answer, or a timeout (status 0, code "timeout"). A 400 code names
 * what was refused, such as unknown_event, unknown_country, unknown_detail,
 * unknown_extended, unknown_lane or not_in_record; ask answers bad_request
 * (400) for a missing or too-long question. A parameter that does not parse
 * (limit "abc") is bad_parameter (422). The other codes include bad_key (401),
 * rate_limited and out_of_credits (429), daily_cap, not_found (404),
 * plan_limit (403, the squawk clip), clip_expired, ask_unavailable and
 * ask_paused (503).
 */
export class HeliousError extends Error {
  status: number;
  code?: string;
  body?: unknown;
  retryAfter?: number;
  constructor(status: number, message: string, code?: string, body?: unknown, retryAfter?: number) {
    super(\`\${status} \${code ?? ""} \${message}\`.trim());
    this.name = "HeliousError";
    this.status = status;
    this.code = code;
    this.body = body;
    this.retryAfter = retryAfter;
  }
}

export interface HeliousOptions {
  /** Your key. Defaults to process.env.HELIOUS_API_KEY where that exists; without one the API answers on the keyless allowance. */
  apiKey?: string;
  baseUrl?: string;
  /** Milliseconds before a request is abandoned. Default 30000; Ask Helious uses at least 120000. */
  timeoutMs?: number;
  /** Retries for GET requests on network errors and 502/503/504. Default 2. */
  maxRetries?: number;
  /** A fetch implementation, for runtimes without a global one. */
  fetch?: typeof fetch;
  /** Sent outside browsers only; browsers do not allow the User-Agent header to be set. */
  userAgent?: string;
}

function clean(params: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null) continue;
    if (typeof v === "boolean") out[k] = v ? "1" : "0";
    else if (Array.isArray(v)) out[k] = v.join(",");
    else out[k] = String(v);
  }
  return out;
}

function cleanBody(fields: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(fields)) if (v !== undefined && v !== null) out[k] = v;
  return out;
}

function seg(value: string | number): string {
  return encodeURIComponent(String(value));
}

/**
 * A method's options, read once before any request: each camelCase key, else
 * the API's snake_case name for it (daysAhead or days_ahead). A key that is
 * neither, or a required option left out, throws a TypeError, so a typo is
 * never sent as a request that is charged and answers the default.
 */
function readParams(method: string, params: unknown, keys: Record<string, string>, required: string[], shorthand?: string): Record<string, unknown> {
  if (shorthand !== undefined && typeof params === "string") params = { [shorthand]: params };
  if (params === undefined || params === null) params = {};
  if (typeof params !== "object" || Array.isArray(params)) {
    throw new TypeError(\`helious: \${method}() takes an options object\${shorthand ? \` or the \${shorthand} as a string\` : ""}, not \${Array.isArray(params) ? "an array" : typeof params}\`);
  }
  const given = params as Record<string, unknown>;
  const known = new Set<string>();
  for (const [camel, snake] of Object.entries(keys)) known.add(camel).add(snake);
  const unknown = Object.keys(given).filter((k) => !known.has(k));
  if (unknown.length) {
    const names = Object.keys(keys);
    const snakes = Object.entries(keys).filter(([c, s]) => c !== s).map(([, s]) => s);
    throw new TypeError(
      \`helious: \${method}() has no option \${unknown.map((k) => JSON.stringify(k)).join(", ")}. \` +
        \`It takes \${names.length ? names.join(", ") : "no options"}\${snakes.length ? \` (or the API's names: \${snakes.join(", ")})\` : ""}.\`,
    );
  }
  const out: Record<string, unknown> = {};
  for (const [camel, snake] of Object.entries(keys)) out[camel] = given[camel] !== undefined && given[camel] !== null ? given[camel] : given[snake];
  for (const r of required) {
    if (out[r] === undefined || out[r] === null) throw new TypeError(\`helious: \${method}() needs \${r}\`);
  }
  return out;
}

function envKey(): string | undefined {
  try {
    const env = (globalThis as any).process?.env as Record<string, string | undefined> | undefined;
    return env?.HELIOUS_API_KEY;
  } catch {
    return undefined; // Deno without --allow-env throws on the read
  }
}

const RETRY_STATUSES = new Set([502, 503, 504]);
const MAX_RETRY_AFTER_S = 10;

class NetworkFailure extends Error {
  cause: unknown;
  constructor(cause: unknown) {
    super("network failure");
    this.cause = cause;
  }
}
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

interface SendOptions {
  query?: Record<string, string>;
  body?: unknown;
  accept?: string;
  slow?: boolean;
}

export class Helious {
  readonly apiKey?: string;
  readonly baseUrl: string;
  private readonly timeoutMs: number;
  private readonly maxRetries: number;
  private readonly fetchImpl: (input: string | URL, init?: RequestInit) => Promise<Response>;
  private readonly headers: Record<string, string>;

  constructor(options: HeliousOptions = {}) {
    this.apiKey = options.apiKey ?? envKey();
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\\/+$/, "");
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.maxRetries = options.maxRetries ?? 2;
    const f = options.fetch ?? (typeof fetch === "function" ? fetch : undefined);
    if (!f) throw new Error("helious: no fetch available; pass one in options.fetch");
    // Never call fetch with this client as its receiver: browsers throw "Illegal invocation".
    this.fetchImpl = (input, init) => f(input, init);
    this.headers = { Accept: "application/json" };
    const inBrowser = typeof (globalThis as any).document !== "undefined" || typeof (globalThis as any).WorkerGlobalScope !== "undefined";
    if (!inBrowser) this.headers["User-Agent"] = options.userAgent ?? \`helious-typescript/\${VERSION}\`;
    if (this.apiKey) this.headers.Authorization = \`Bearer \${this.apiKey}\`;
  }

  /** One attempt, the timeout covering the headers and the body read, for answers and errors alike. */
  private async attempt<T>(method: string, url: URL, headers: Record<string, string>, body: unknown, timeoutMs: number, consume: (resp: Response) => Promise<T>): Promise<{ ok: true; value: T } | { ok: false; resp: Response; text: string }> {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    // The deadline is raced against the whole exchange, so it holds even for a
    // fetch that ignores the abort signal, and covers the body read.
    const deadline = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        controller.abort();
        reject(new HeliousError(0, \`timed out after \${timeoutMs} ms\`, "timeout"));
      }, timeoutMs);
    });
    const exchange = (async () => {
      let resp: Response;
      try {
        resp = await this.fetchImpl(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal });
      } catch (err) {
        throw new NetworkFailure(err); // nothing reached the server, or the connection dropped before the headers
      }
      if (!resp.ok) return { ok: false as const, resp, text: await resp.text() };
      return { ok: true as const, value: await consume(resp) };
    })();
    try {
      return await Promise.race([exchange, deadline]);
    } catch (err: any) {
      if (err instanceof HeliousError) throw err;
      if (controller.signal.aborted) throw new HeliousError(0, \`timed out after \${timeoutMs} ms\`, "timeout");
      throw err;
    } finally {
      clearTimeout(timer);
      exchange.catch(() => {}); // a late rejection after the deadline is not unhandled
    }
  }

  private async send<T>(method: string, path: string, opts: SendOptions, consume: (resp: Response) => Promise<T>): Promise<T> {
    const url = new URL(this.baseUrl + path);
    for (const [k, v] of Object.entries(opts.query ?? {})) url.searchParams.set(k, v);
    const headers: Record<string, string> = { ...this.headers };
    if (opts.accept) headers.Accept = opts.accept;
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    const timeoutMs = opts.slow ? Math.max(this.timeoutMs, SLOW_TIMEOUT_MS) : this.timeoutMs;
    const retriable = method === "GET";
    let attempt = 0;
    for (;;) {
      let result: { ok: true; value: T } | { ok: false; resp: Response; text: string };
      try {
        result = await this.attempt(method, url, headers, opts.body, timeoutMs, consume);
      } catch (err) {
        // Only a failure before any headers arrived is retried, and only for GET; a timeout,
        // a dropped body or a bad JSON body is reported as it is.
        if (!(err instanceof NetworkFailure)) throw err;
        if (!retriable || attempt >= this.maxRetries) throw err.cause;
        await sleep(500 * 2 ** attempt);
        attempt++;
        continue;
      }
      if (result.ok) return result.value;
      const resp = result.resp;
      if (retriable && attempt < this.maxRetries && RETRY_STATUSES.has(resp.status)) {
        const ra = Number(resp.headers.get("retry-after"));
        if (!(ra > MAX_RETRY_AFTER_S)) {
          await sleep(500 * 2 ** attempt);
          attempt++;
          continue;
        }
      }
      throw errorFrom(resp, result.text);
    }
  }

  private request(method: string, path: string, opts: SendOptions = {}): Promise<Envelope> {
    return this.send(method, path, opts, async (resp) => (await resp.json()) as Envelope);
  }

  private requestBytes(method: string, path: string, query?: Record<string, string>): Promise<ArrayBuffer> {
    return this.send(method, path, { query, accept: "*/*" }, (resp) => resp.arrayBuffer());
  }

${tsParts.map((p) => p.method).join("\n\n")}
}

function errorFrom(resp: Response, text: string): HeliousError {
  let body: any = undefined;
  let code: string | undefined;
  let message = resp.statusText || "error";
  try {
    body = JSON.parse(text);
    const err = body?.error ?? body;
    if (err && typeof err === "object") {
      code = err.code ?? body.code;
      message = err.message ?? err.reason ?? body.message ?? body.reason ?? message;
    } else if (typeof err === "string") {
      message = err;
      code = body?.code;
    }
  } catch {
    message = (text || message).slice(0, 300);
  }
  const ra = resp.headers.get("retry-after");
  const retryAfter = ra && !Number.isNaN(Number(ra)) ? Number(ra) : undefined;
  return new HeliousError(resp.status, message, code, body, retryAfter);
}

${tsParts.map((p) => p.iface).filter(Boolean).join("\n")}
export default Helious;
`;

fs.mkdirSync(path.join(tsOut, "src"), { recursive: true });
fs.writeFileSync(path.join(tsOut, "src", "index.ts"), ts);

// A methods table for both READMEs.
const table = ["| Method | Endpoint | What it returns |", "|---|---|---|"];
for (const e of endpoints) {
  table.push(`| \`${e.name}\` / \`${tsIdent(e.name)}\` | ${e.verb} ${e.path} | ${e.summary} |`);
}
fs.writeFileSync(path.join(pyOut, "METHODS.md"), table.join("\n") + "\n");
fs.writeFileSync(path.join(tsOut, "METHODS.md"), table.join("\n") + "\n");
console.log(`generated ${endpoints.length} methods -> ${pyOut} (${PY_VERSION}) and ${tsOut} (${TS_VERSION})`);
