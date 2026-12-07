"""Make the Admetos event bus deliver Scalar deal events for every mapped org.

    python scripts/admetos_subscriptions.py            # every org
    python scripts/admetos_subscriptions.py <org id>   # one org

The same work the daily Modal job and each Admetos sign-in do. Idempotent.
"""
from __future__ import annotations

import asyncio
import json
import sys

from marketer import admetos_bus


async def main(orgs: list[str]) -> int:
    if admetos_bus.bus_config() is None:
        print("the Admetos event bus is not configured", file=sys.stderr)
        return 1
    if not orgs:
        print(json.dumps(await admetos_bus.ensure_all(), indent=2))
        return 0
    failed = 0
    for org in orgs:
        r = await admetos_bus.ensure_subscriptions(org)
        print(json.dumps({"org": org, "ok": r.ok, "reason": r.reason, "kept": r.kept,
                          "created": r.created, "removed": r.removed}))
        failed += not r.ok
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
