// Generates the Helious client libraries from the public OpenAPI file.
//
//   node generate.mjs <openapi.json> <out-python-dir> <out-ts-dir>
//
// One table of endpoints drives both outputs, so the Python and TypeScript
// clients always expose the same methods with the same parameters. Responses
// are the documented envelope (summary, source, data, meta); the data part is
// left untyped on purpose: the API documents it per endpoint, and a wrong
// static type would be worse than none.

import fs from "node:fs";
import path from "node:path";

const [specPath, pyOut, tsOut] = process.argv.slice(2);
if (!specPath || !pyOut || !tsOut) {
  console.error("usage: node generate.mjs <openapi.json> <out-python-dir> <out-ts-dir>");
  process.exit(2);
}
const spec = JSON.parse(fs.readFileSync(specPath, "utf8"));
const VERSION = "0.1.0";
const BASE = "https://api.helious.io";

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
      body = Object.entries(schema.properties || {}).map(([n, s]) => ({
        name: n,
        type: s.type || "string",
        required: (schema.required || []).includes(n),
        description: (s.description || "").replace(/\s+/g, " ").trim(),
      }));
    }
  }
  if (body) {
    const bodyNames = new Set(body.map((b) => b.name));
    for (let i = queryParams.length - 1; i >= 0; i--) if (bodyNames.has(queryParams[i].name)) queryParams.splice(i, 1);
  }
  const ok = op.responses?.["200"];
  const binary = !!ok?.content?.["audio/mpeg"];
  endpoints.push({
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
  });
}

const PY_TYPES = { string: "str", integer: "int", boolean: "bool", number: "float" };
const TS_TYPES = { string: "string", integer: "number", boolean: "boolean", number: "number" };

function pyDoc(e) {
  const lines = [e.summary + "."];
  if (e.description) lines.push("", e.description);
  const params = [...e.pathParams, ...e.queryParams, ...(e.body || [])];
  if (params.length) {
    lines.push("", "Args:");
    for (const q of params) {
      lines.push(`    ${q.name}: ${q.description || (q.required ? "required." : "optional.")}`);
    }
  }
  lines.push("", `${e.verb} ${e.path}`);
  return lines.map((l) => (l ? "        " + l : "")).join("\n");
}

function pyMethod(e, isAsync) {
  const aw = isAsync ? "await " : "";
  const df = isAsync ? "async def" : "def";
  const sig = ["self"];
  for (const p of e.pathParams) sig.push(`${p.name}: ${PY_TYPES[p.type] || "str"}`);
  const opt = [...e.queryParams, ...(e.body || [])];
  const requiredBody = opt.filter((q) => q.required);
  const optional = opt.filter((q) => !q.required);
  for (const q of requiredBody) sig.push(`${q.name}: ${PY_TYPES[q.type] || "str"}`);
  if (optional.length) sig.push("*");
  for (const q of optional) sig.push(`${q.name}: ${PY_TYPES[q.type] || "str"} | None = None`);
  let pathExpr = JSON.stringify(e.path);
  if (e.pathParams.length) {
    pathExpr = "f" + JSON.stringify(e.path).replace(/\{(\w+)\}/g, "{_seg($1)}");
  }
  const lines = [];
  lines.push(`    ${df} ${e.name}(${sig.join(", ")}) -> ${e.binary ? "bytes" : "Envelope"}:`);
  lines.push(`        """${pyDoc(e).trimStart()}`);
  lines.push(`        """`);
  if (e.body) {
    lines.push(`        body = _body({${e.body.map((b) => `${JSON.stringify(b.name)}: ${b.name}`).join(", ")}})`);
    lines.push(`        params = _clean({${e.queryParams.map((q) => `${JSON.stringify(q.name)}: ${q.name}`).join(", ")}})`);
    lines.push(`        return ${aw}self._request("${e.verb}", ${pathExpr}, params=params, json=body)`);
  } else if (e.binary) {
    lines.push(`        return ${aw}self._request_bytes("${e.verb}", ${pathExpr}, params=_clean({${e.queryParams.map((q) => `${JSON.stringify(q.name)}: ${q.name}`).join(", ")}}))`);
  } else {
    lines.push(`        params = _clean({${e.queryParams.map((q) => `${JSON.stringify(q.name)}: ${q.name}`).join(", ")}})`);
    lines.push(`        return ${aw}self._request("${e.verb}", ${pathExpr}, params=params)`);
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
payload) and "meta". Errors raise HeliousError with the HTTP status
and the API's error code.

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

__version__ = "${VERSION}"
__all__ = ["Helious", "AsyncHelious", "Envelope", "Source", "HeliousError"]

DEFAULT_BASE_URL = "${BASE}"
_RETRY_STATUSES = {502, 503, 504}


class HeliousError(Exception):
    """A non-2xx answer from the API.

    "status" is the HTTP status. "code" is the API's error code when it
    sent one ("rate_limited", "out_of_credits", "plan_required",
    "bad_request" and so on). "body" is the parsed JSON body, which for
    "out_of_credits" carries "credits_left", "resets_on" and the links
    to top up or upgrade.
    """

    def __init__(self, status: int, message: str, code: str | None = None, body: Any = None, retry_after: float | None = None):
        super().__init__(f"{status} {code or ''} {message}".strip())
        self.status = status
        self.code = code
        self.message = message
        self.body = body
        self.retry_after = retry_after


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
                message = err.get("message") or body.get("message") or message
            elif isinstance(err, str):
                message = err
                code = body.get("code")
    except ValueError:
        message = (resp.text or message)[:300]
    retry_after = None
    ra = resp.headers.get("retry-after")
    if ra:
        try:
            retry_after = float(ra)
        except ValueError:
            retry_after = None
    raise HeliousError(resp.status_code, message, code=code, body=body, retry_after=retry_after)


class _Base:
    def __init__(self, api_key: str | None = None, *, base_url: str = DEFAULT_BASE_URL, timeout: float = 30.0, max_retries: int = 2, user_agent: str | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get("HELIOUS_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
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
            except httpx.TransportError:
                if attempt >= self.max_retries:
                    raise
                time.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            if resp.status_code in _RETRY_STATUSES and attempt < self.max_retries:
                time.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            _raise_for(resp)
            return resp

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None) -> Envelope:
        resp = self._send(method, path, params=params or None, json=json)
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
            except httpx.TransportError:
                if attempt >= self.max_retries:
                    raise
                await asyncio.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            if resp.status_code in _RETRY_STATUSES and attempt < self.max_retries:
                await asyncio.sleep(0.5 * (2**attempt))
                attempt += 1
                continue
            _raise_for(resp)
            return resp

    async def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None) -> Envelope:
        resp = await self._send(method, path, params=params or None, json=json)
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

function tsDoc(e, indent = "  ") {
  const lines = [e.summary + "."];
  if (e.description) lines.push("", e.description);
  const params = [...e.pathParams, ...e.queryParams, ...(e.body || [])];
  if (params.length) {
    lines.push("");
    for (const q of params) lines.push(`@param ${snakeToCamel(q.name)} ${q.description || (q.required ? "required." : "optional.")}`);
  }
  lines.push("", `${e.verb} ${e.path}`);
  return `${indent}/**\n` + lines.map((l) => `${indent} *${l ? " " + l : ""}`).join("\n") + `\n${indent} */`;
}

function tsMethod(e) {
  const pathArgs = e.pathParams.map((p) => `${snakeToCamel(p.name)}: ${TS_TYPES[p.type] || "string"}`);
  const opt = [...e.queryParams, ...(e.body || [])];
  const typeName = e.name.split("_").map((s) => s[0].toUpperCase() + s.slice(1)).join("") + "Params";
  const hasOpts = opt.length > 0;
  const allOptional = opt.every((q) => !q.required);
  const sig = [...pathArgs];
  if (hasOpts) sig.push(`params${allOptional ? "?" : ""}: ${typeName}`);
  const ret = e.binary ? "Promise<ArrayBuffer>" : "Promise<Envelope>";
  let pathExpr = JSON.stringify(e.path);
  if (e.pathParams.length) pathExpr = "`" + e.path.replace(/\{(\w+)\}/g, (_, n) => "${seg(" + snakeToCamel(n) + ")}") + "`";
  const qMap = e.queryParams.map((q) => `${JSON.stringify(q.name)}: params?.${snakeToCamel(q.name)}`).join(", ");
  const lines = [];
  if (hasOpts) {
    lines.push(`export interface ${typeName} {`);
    for (const q of opt) {
      if (q.description) lines.push(`  /** ${q.description} */`);
      lines.push(`  ${snakeToCamel(q.name)}${q.required ? "" : "?"}: ${TS_TYPES[q.type] || "string"};`);
    }
    lines.push("}", "");
  }
  const method = [];
  method.push(tsDoc(e));
  method.push(`  ${e.name.replace(/_([a-z0-9])/g, (_, c) => c.toUpperCase())}(${sig.join(", ")}): ${ret} {`);
  if (e.body) {
    const bMap = e.body.map((b) => `${JSON.stringify(b.name)}: params${b.required ? "" : "?"}.${snakeToCamel(b.name)}`).join(", ");
    method.push(`    return this.request("${e.verb}", ${pathExpr}, { query: clean({ ${qMap} }), body: cleanBody({ ${bMap} }) });`);
  } else if (e.binary) {
    method.push(`    return this.requestBytes("${e.verb}", ${pathExpr}, clean({ ${qMap} }));`);
  } else {
    method.push(`    return this.request("${e.verb}", ${pathExpr}, { query: clean({ ${qMap} }) });`);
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
 *     import { Helious } from "helious";
 *
 *     const client = new Helious();            // reads HELIOUS_API_KEY, or works keyless
 *     const r = await client.auctions({ tenor: "10y", limit: 3 });
 *     console.log(r.summary);                  // one sentence with the numbers in it
 *     console.log(r.source.url);               // the page to credit
 *     const rows = r.data.auctions;            // the raw data, documented per endpoint
 *
 * Every method resolves to the API's envelope: summary (the answer as a
 * sentence), source (who to credit and the page to link), data (the raw
 * payload) and meta. A non-2xx answer rejects with HeliousError carrying the
 * HTTP status and the API's error code.
 *
 * This file is generated from the public OpenAPI document by
 * tools/generate.mjs in the repository. Edit the generator, not this file.
 */

export const VERSION = "${VERSION}";
export const DEFAULT_BASE_URL = "${BASE}";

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
  /** The raw payload, documented per endpoint at helious.io/developers. */
  data: T;
  meta?: Record<string, unknown>;
  plan_limit?: unknown;
  record_start?: unknown;
  [key: string]: unknown;
}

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
  /** Your key. Defaults to process.env.HELIOUS_API_KEY; without one the API answers on the keyless allowance. */
  apiKey?: string;
  baseUrl?: string;
  /** Milliseconds before a request is abandoned. Default 30000. */
  timeoutMs?: number;
  /** Retries on network errors and 502/503/504. Default 2. */
  maxRetries?: number;
  /** A fetch implementation, for runtimes without a global one. */
  fetch?: typeof fetch;
  userAgent?: string;
}

type Query = Record<string, string | number | boolean | undefined>;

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

const RETRY_STATUSES = new Set([502, 503, 504]);

export class Helious {
  readonly apiKey?: string;
  readonly baseUrl: string;
  private readonly timeoutMs: number;
  private readonly maxRetries: number;
  private readonly fetchImpl: typeof fetch;
  private readonly headers: Record<string, string>;

  constructor(options: HeliousOptions = {}) {
    const env = (globalThis as any).process?.env as Record<string, string | undefined> | undefined;
    this.apiKey = options.apiKey ?? env?.HELIOUS_API_KEY;
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\\/+$/, "");
    this.timeoutMs = options.timeoutMs ?? 30000;
    this.maxRetries = options.maxRetries ?? 2;
    const f = options.fetch ?? (typeof fetch === "function" ? fetch : undefined);
    if (!f) throw new Error("helious: no fetch available; pass one in options.fetch");
    this.fetchImpl = f;
    this.headers = { Accept: "application/json", "User-Agent": options.userAgent ?? \`helious-typescript/\${VERSION}\` };
    if (this.apiKey) this.headers.Authorization = \`Bearer \${this.apiKey}\`;
  }

  private async send(method: string, path: string, query?: Record<string, string>, body?: unknown, accept?: string): Promise<Response> {
    const url = new URL(this.baseUrl + path);
    for (const [k, v] of Object.entries(query ?? {})) url.searchParams.set(k, v);
    const headers: Record<string, string> = { ...this.headers };
    if (accept) headers.Accept = accept;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let attempt = 0;
    for (;;) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this.timeoutMs);
      let resp: Response;
      try {
        resp = await this.fetchImpl(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal });
      } catch (err) {
        clearTimeout(timer);
        if (attempt >= this.maxRetries) throw err;
        await new Promise((r) => setTimeout(r, 500 * 2 ** attempt));
        attempt++;
        continue;
      }
      clearTimeout(timer);
      if (RETRY_STATUSES.has(resp.status) && attempt < this.maxRetries) {
        await new Promise((r) => setTimeout(r, 500 * 2 ** attempt));
        attempt++;
        continue;
      }
      if (!resp.ok) await raiseFor(resp);
      return resp;
    }
  }

  private async request(method: string, path: string, opts: { query?: Record<string, string>; body?: unknown } = {}): Promise<Envelope> {
    const resp = await this.send(method, path, opts.query, opts.body);
    return (await resp.json()) as Envelope;
  }

  private async requestBytes(method: string, path: string, query?: Record<string, string>): Promise<ArrayBuffer> {
    const resp = await this.send(method, path, query, undefined, "*/*");
    return resp.arrayBuffer();
  }

${tsParts.map((p) => p.method).join("\n\n")}
}

async function raiseFor(resp: Response): Promise<never> {
  let body: any = undefined;
  let code: string | undefined;
  let message = resp.statusText || "error";
  const text = await resp.text();
  try {
    body = JSON.parse(text);
    const err = body?.error ?? body;
    if (err && typeof err === "object") {
      code = err.code ?? body.code;
      message = err.message ?? body.message ?? message;
    } else if (typeof err === "string") {
      message = err;
      code = body?.code;
    }
  } catch {
    message = (text || message).slice(0, 300);
  }
  const ra = resp.headers.get("retry-after");
  const retryAfter = ra && !Number.isNaN(Number(ra)) ? Number(ra) : undefined;
  throw new HeliousError(resp.status, message, code, body, retryAfter);
}

${tsParts.map((p) => p.iface).filter(Boolean).join("\n")}
export default Helious;
`;

fs.mkdirSync(path.join(tsOut, "src"), { recursive: true });
fs.writeFileSync(path.join(tsOut, "src", "index.ts"), ts);

// A methods table for both READMEs.
const table = ["| Method | Endpoint | What it returns |", "|---|---|---|"];
for (const e of endpoints) {
  const tsName = e.name.replace(/_([a-z0-9])/g, (_, c) => c.toUpperCase());
  table.push(`| \`${e.name}\` / \`${tsName}\` | ${e.verb} ${e.path} | ${e.summary} |`);
}
fs.writeFileSync(path.join(pyOut, "METHODS.md"), table.join("\n") + "\n");
fs.writeFileSync(path.join(tsOut, "METHODS.md"), table.join("\n") + "\n");
console.log(`generated ${endpoints.length} methods -> ${pyOut} and ${tsOut}`);
