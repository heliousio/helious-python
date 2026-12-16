"""Smoke test on the free endpoints only (/v1/access and /v1/build-plan), so it costs no credits.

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

    plan = client.build_plan()
    if not isinstance(plan.data, dict) or "recipes" not in plan.data:
        fail("build_plan data has no 'recipes' key")
    print(f"PASS  build_plan: {len(plan.data['recipes'])} recipes")

    try:
        client.series("no-such-series-xyz")
        fail("a bad slug did not raise")
    except HeliousError as e:
        # 404 with budget, 429 out_of_credits once the keyless budget is spent: both are HeliousError.
        if e.status not in (404, 429):
            fail(f"expected 404 or 429 for a bad slug, got {e.status} {e.code}")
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
