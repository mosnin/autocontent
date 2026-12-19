"""Reserve once, then confirm by observation. Recovery has no write path to Meta."""

from __future__ import annotations

import json

from ..config import settings
from ..db import get_pool
from ..repos import ads
from .meta_ads import Meta, check, money, Held


def snapshot(campaign):
    if not campaign.external_campaign_id:
        return {}
    return {
        "meta_target": dict(
            remote=campaign.external_campaign_id,
            account=str(campaign.ad_account_id),
            status=campaign.status,
            budget=str(campaign.daily_budget_usd),
        )
    }


async def _confirm(api, receipt):
    status, budget = await api.campaign(receipt["remote_campaign"])
    check(
        (status, budget) == (receipt["status"], receipt["budget"]),
        "Meta change unresolved. Reconcile before retrying.",
    )
    pool = await get_pool()
    uid = receipt["user_id"]
    approval = receipt["approval_id"]
    async with pool.acquire() as conn, conn.transaction():
        changed = await conn.fetchval(
            """update ad_meta_receipts set confirmed_at=now()
          where approval_id=$1 and user_id=$2 and confirmed_at is null returning true""",
            approval,
            uid,
        )
        if not changed:
            return
        row = await conn.fetchrow(
            """update ad_approvals set status='executed',updated_at=now()
            where id=$1 and user_id=$2 and status='approved' returning action,decided_by,dollar_delta_usd""",
            approval,
            uid,
        )
        check(row, "Approval no longer available")
        updated = await conn.fetchval(
            """update ad_campaigns set status=$1,daily_budget_usd=$2,updated_at=now()
          where id=$3 and user_id=$4 and external_campaign_id=$5 and ad_account_id=$6
          and exists(select 1 from ad_accounts where user_id=$4 and id=$6 and external_account_id=$7)
          returning true""",
            status,
            budget,
            receipt["campaign_id"],
            uid,
            receipt["remote_campaign"],
            receipt["account_id"],
            receipt["remote_account"],
        )
        check(updated, "Campaign mapping changed")
        await conn.execute(
            """insert into ad_actions_log (user_id,actor,actor_email,action,platform,target_type,target_id,dollar_delta_usd,after_json)
          values ($1,'user',$2,$3,'meta_ads','ad_campaign',$4,$5,$6)""",
            uid,
            row["decided_by"] or "",
            row["action"],
            str(receipt["campaign_id"]),
            row["dollar_delta_usd"],
            json.dumps(
                dict(
                    approval_id=str(approval),
                    status=status,
                    daily_budget_usd=str(budget),
                    confirmed_by="provider_readback",
                )
            ),
        )


async def recover(account):
    pool = await get_pool()
    receipt = await pool.fetchrow(
        """select * from ad_meta_receipts where user_id=$1 and account_id=$2
        and remote_account=$3 and confirmed_at is null""",
        account.user_id,
        account.id,
        account.external_account_id,
    )
    if not receipt:
        return False
    api = Meta(account)
    async with api.client:
        await api.verify()
        await _confirm(api, receipt)
    return True


async def execute(approval, campaign):
    uid = campaign.user_id
    account = await ads.get_account(campaign.ad_account_id, user_id=uid)
    check(
        account
        and approval.ad_account_id == account.id
        and approval.user_id == uid
        and approval.campaign_id == campaign.id
        and approval.status == "approved",
        "Missing approved target",
    )
    check(
        campaign.external_campaign_id
        and snapshot(campaign)["meta_target"] == approval.payload.get("meta_target"),
        "Stale approval",
    )
    check(settings.meta_writes_enabled, "Meta writes disabled")
    remote = campaign.external_campaign_id
    api = Meta(account)
    async with api.client:
        await api.verify()
        status, budget = await api.campaign(remote)
        check(
            (status, budget) == (campaign.status, campaign.daily_budget_usd),
            "Remote campaign changed since approval",
        )
        if approval.action == "budget.change":
            new = money(approval.payload.get("new_daily_budget_usd"))
            check(new > 0 and new != budget, "Expected a different positive budget")
            if new > budget:
                await api.guard_growth(account, remote, new)
            budget = new
            change = {"daily_budget": str(int(budget * 100))}
        elif approval.action == "campaign.activate" and status == "paused":
            await api.guard_growth(account, remote, budget)
            status = "active"
            change = {"status": "ACTIVE"}
        elif approval.action == "campaign.paused" and status == "active":
            status = "paused"
            change = {"status": "PAUSED"}
        else:
            raise Held("Unsupported Meta transition")
        pool = await get_pool()
        receipt = await pool.fetchrow(
            """insert into ad_meta_receipts
          (approval_id,user_id,account_id,campaign_id,remote_account,remote_campaign,status,budget)
          select p.id,p.user_id,a.id,c.id,a.external_account_id,c.external_campaign_id,$1,$2
          from ad_approvals p join ad_campaigns c on c.id=p.campaign_id and c.user_id=p.user_id
          join ad_accounts a on a.id=c.ad_account_id and a.user_id=p.user_id
          where p.id=$3 and p.user_id=$4 and p.status='approved' and p.action=$5
          and a.id=$6 and a.external_account_id=$7 and c.external_campaign_id=$8
          and c.status=$9 and c.daily_budget_usd=$10 and a.updated_at=$11
          and (p.action='campaign.paused' or (a.status='active' and not a.killswitch))
          on conflict do nothing returning *""",
            status,
            budget,
            approval.id,
            uid,
            approval.action,
            account.id,
            account.external_account_id,
            remote,
            campaign.status,
            campaign.daily_budget_usd,
            account.updated_at,
        )
        check(receipt, "Outstanding operation or stale state. Reconcile first.")
        await api.write_once(remote, change)
        await _confirm(api, receipt)
    updated = await ads.get_campaign(campaign.id, user_id=uid)
    return {"status": "executed", "campaign": updated.model_dump(mode="json")}


async def recover_pending():
    """Bound simultaneous readbacks. Leave held receipts for the next pass."""
    import asyncio

    result = {"confirmed": 0, "held": 0}
    if not settings.ads_enabled or not settings.meta_bindings:
        return result
    pool = await get_pool()
    rows = await pool.fetch("""select user_id,account_id from ad_meta_receipts
        where confirmed_at is null and dispatched_at < now() - interval '30 seconds'
        order by dispatched_at""")

    async def confirm(row):
        account = await ads.get_account(row["account_id"], user_id=row["user_id"])
        if not account or account.status != "active":
            return "held"
        try:
            return "confirmed" if await recover(account) else "held"
        except Held:
            return "held"

    for start in range(0, len(rows), 4):
        for status in await asyncio.gather(*(confirm(r) for r in rows[start : start + 4])):
            result[status] += 1
    return result
