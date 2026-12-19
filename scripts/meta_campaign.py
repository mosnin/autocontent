"""Operator command. Never posts to Meta. Configure the account binding separately."""

import argparse
import asyncio
from uuid import UUID

from marketer.db import close_pool
from marketer.repos import ads
from marketer.services import ad_workflows, meta_ads, meta_receipts


async def run(args):
    try:
        account = await ads.get_account(args.account, user_id=args.user)
        if not account:
            raise SystemExit("Account unavailable")
        if args.action == "link":
            if not (args.draft and args.remote):
                raise SystemExit("Supply --draft and --remote")
            await meta_ads.bind_campaign(account, args.draft, args.remote)
            print("Linked existing campaign")
        elif args.action == "recover":
            print("Confirmed" if await meta_receipts.recover(account) else "No pending receipt")
        else:
            print(
                "Daily rows",
                await ad_workflows.sync_account_metrics(user_id=args.user, account_id=args.account),
            )
    except meta_ads.Held as exc:
        raise SystemExit(str(exc)) from None
    finally:
        await close_pool()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["link", "sync", "recover"])
    parser.add_argument("--user", required=True)
    parser.add_argument("--account", type=UUID, required=True)
    parser.add_argument("--draft", type=UUID)
    parser.add_argument("--remote")
    asyncio.run(run(parser.parse_args()))
