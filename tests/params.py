"""Offline checks on call shapes and the reported version. A mock transport
answers every request, so nothing reaches the API and nothing is charged.

    python tests/params.py
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx  # noqa: E402

import helious  # noqa: E402
from helious import Helious  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"PASS  {name}")
    else:
        print(f"FAIL  {name}" + (f": {detail}" if detail else ""))
        failures.append(name)


def recorder() -> tuple[list[httpx.Request], Helious]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"summary": "ok", "source": {"name": "Helious", "url": "https://helious.io/"}, "data": {}})

    client = Helious(max_retries=0)
    client._client.close()
    client._client = httpx.Client(base_url=client.base_url, headers=client._headers, transport=httpx.MockTransport(handler))
    return calls, client


def main() -> None:
    # The main argument is positional, as the TypeScript string shorthand mirrors.
    calls, client = recorder()
    client.calendar_history("cpi")
    u = calls[-1].url
    check('calendar_history("cpi") sends event=cpi', u.path == "/v1/calendar/history" and u.params.get("event") == "cpi", str(u))

    client.series("cpi")
    check('series("cpi") reads /v1/series/cpi', calls[-1].url.path == "/v1/series/cpi", str(calls[-1].url))

    client.ask("What moved the 10-year?", thread_id="t1")
    body = json.loads(calls[-1].content)
    check('ask("...") posts the question', calls[-1].method == "POST" and body == {"question": "What moved the 10-year?", "thread_id": "t1"}, str(body))

    client.calendar(days_ahead=1)
    check("calendar(days_ahead=1) sends days_ahead=1", calls[-1].url.params.get("days_ahead") == "1", str(calls[-1].url))

    # A misspelled keyword is refused by Python itself, before any request.
    before = len(calls)
    try:
        client.calendar(days_ahaed=1)  # type: ignore[call-arg]
        raised = False
    except TypeError:
        raised = True
    check("an unknown keyword raises TypeError before any request", raised and len(calls) == before, f"raised={raised} requests={len(calls) - before}")

    # The version the client reports.
    client.access()
    ua = calls[-1].headers.get("user-agent", "")
    check("__version__ is 0.1.3", helious.__version__ == "0.1.3", helious.__version__)
    check("User-Agent reports helious-python/0.1.3", ua.startswith("helious-python/0.1.3 "), ua)

    client.close()
    if failures:
        print(f"{len(failures)} PARAM CHECK(S) FAILED")
        sys.exit(1)
    print("ALL PARAM CHECKS PASSED")


if __name__ == "__main__":
    main()
