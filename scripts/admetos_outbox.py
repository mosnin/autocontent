"""Operate Marketer's outbox of Admetos events (marketer.admetos_outbox).

    python scripts/admetos_outbox.py dead-letters        # list, newest first
    python scripts/admetos_outbox.py redrive <event id>  # put one back
    python scripts/admetos_outbox.py drain               # publish what is due now

The minute Modal job drains on its own; this is for an operator. A dead
letter is listed without its event's data, as the contract's DeadLetter.
"""
from __future__ import annotations

import asyncio
import json
import sys

from marketer import admetos_outbox


async def main(argv: list[str]) -> int:
    cmd, *rest = argv or ["dead-letters"]
    if cmd == "dead-letters":
        print(json.dumps(await admetos_outbox.dead_letters(), indent=2))
        return 0
    if cmd == "redrive" and len(rest) == 1:
        ok = await admetos_outbox.redrive(rest[0])
        print("redriven" if ok else "not a dead letter", file=sys.stderr if not ok else sys.stdout)
        return 0 if ok else 1
    if cmd == "drain":
        if admetos_outbox.publish_config() is None:
            print("the Admetos event bus is not configured", file=sys.stderr)
            return 1
        print(json.dumps(await admetos_outbox.drain()))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
