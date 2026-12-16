"""Smoke test on the free keyless endpoints only, so it costs no credits.

    python tests/smoke.py
"""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from helious import AsyncHelious, Helious, HeliousError  # noqa: E402


def fail(message: str) -> None:
    print(f"FAIL  {message}")
    sys.exit(1)


def main() -> None:
    client = Helious()
    access = client.access()
    if not access.summary or not access.source.url:
        fail("access envelope is missing summary or source")
    print(f"PASS  access: {access.summary[:80]}")

    series = client.series_list()
    if not isinstance(series.data, dict) or "series" not in series.data:
        fail("series_list data has no 'series' key")
    print(f"PASS  series_list: {len(series.data['series'])} series")

    try:
        client.series("no-such-series-xyz")
        fail("a bad slug did not raise")
    except HeliousError as e:
        if e.status != 404:
            fail(f"expected 404 for a bad slug, got {e.status}")
        print(f"PASS  error: {e.status} {e.code or ''}".rstrip())

    methods = [m for m in dir(Helious) if not m.startswith("_") and m not in ("close",)]
    if len(methods) < 30:
        fail(f"only {len(methods)} methods on the client")
    print(f"PASS  {len(methods)} methods on the client")

    async def run_async() -> None:
        async with AsyncHelious() as aclient:
            r = await aclient.access()
            if not r.summary:
                fail("async access has no summary")
            print("PASS  async client")

    asyncio.run(run_async())
    print("ALL SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
