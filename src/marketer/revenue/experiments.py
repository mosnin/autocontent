"""Prospective observations. No creative, audience, delivery or budget writes."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from ..db import get_pool
from . import creative_insights, opportunities
from .sources import SourceRefused

PERIOD = timedelta(days=opportunities.COHORT_DAYS)
FOLLOWUP = timedelta(days=opportunities.FOLLOWUP_DAYS)
CYCLES = 3


def result(rows: list[dict], candidate: str, control: str, measured: bool) -> dict:
    pair = [r for r in rows if str(r["reference"]) in (candidate, control)]
    if any(row["gate"] == "claim_review" for row in pair):
        return {"result": "claim_review"}
    comparison = creative_insights.compare(pair, measured=measured)
    status = comparison["status"]
    if status == "retest":
        status = "supported" if str(comparison["reference"]) == candidate else "reversed"
    return {
        "result": status,
        "versions": [
            {
                key: r[key]
                for key in ("reference", "buyers", "early_won_buyers", "per_buyer_cents", "gate")
            }
            for r in pair
        ],
    }


def conclusion(periods: list[dict]) -> str:
    outcomes = [p["result"] for p in periods]
    if "claim_review" in outcomes:
        return "claim_review"
    if "reversed" in outcomes:
        return "reconsider"
    if any(r not in ("supported", "pending") for r in outcomes):
        return "inconclusive"
    if outcomes.count("supported") == CYCLES:
        return "consistent"
    return "observing"


async def track(
    user: str, campaign: UUID, now: datetime, pair: tuple[UUID, UUID] | None = None
) -> dict:
    pool = await get_pool()
    async with (
        pool.acquire() as conn,
        conn.transaction(isolation="repeatable_read", readonly=pair is None),
    ):
        query = """select u.admetos_org_id from users u
                   join ad_campaigns c on c.user_id=u.id
                   join ad_accounts a on a.id=c.ad_account_id and a.user_id=u.id
                   where u.id=$1 and c.id=$2"""
        org = await conn.fetchval(query + (" for update of c" if pair else ""), user, campaign)
        if not org:
            raise SourceRefused(404, "connected campaign not found")
        plan = await conn.fetchrow(
            """select candidate,control,starts_at from revenue_retests
               where user_id=$1 and org_id=$2 and campaign_id=$3 order by starts_at desc limit 1""",
            user,
            org,
            campaign,
        )
        active = plan and now < plan["starts_at"] + PERIOD * CYCLES + FOLLOWUP
        if (
            pair
            and active
            and tuple(map(str, pair)) != (str(plan["candidate"]), str(plan["control"]))
        ):
            raise SourceRefused(409, "an observation is already running")
        if pair and not active:
            prior = await opportunities.snapshot(
                conn, user, campaign, now, opportunities.cohort_days(now)[0]
            )
            baseline = prior["comparison"]
            if baseline["status"] != "retest" or tuple(map(str, pair)) != (
                str(baseline["reference"]),
                str(baseline["control"]),
            ):
                raise SourceRefused(409, "comparison changed, refresh the evidence")
            start = now.astimezone(UTC).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            plan = await conn.fetchrow(
                """insert into revenue_retests(user_id,org_id,campaign_id,candidate,control,starts_at,registered_at)
                   values($1,$2,$3,$4,$5,$6,$7) returning candidate,control,starts_at""",
                user,
                org,
                campaign,
                *pair,
                start,
                now,
            )
        if not plan:
            return {"status": "unregistered", "periods": []}
        candidate, control = str(plan["candidate"]), str(plan["control"])
        periods = []
        for i in range(CYCLES):
            start = plan["starts_at"].astimezone(UTC) + i * PERIOD
            ready = start + PERIOD + FOLLOWUP
            item = {"start": start, "ready": ready, "result": "pending"}
            if now >= ready:
                report = await opportunities.snapshot(conn, user, campaign, now, start)
                item.update(
                    result(
                        report["variants"],
                        candidate,
                        control,
                        report["spend_days"] == opportunities.COHORT_DAYS
                        and report["spend_cents"] >= 0,
                    )
                )
            periods.append(item)
        return {
            "candidate": candidate,
            "control": control,
            "status": conclusion(periods),
            "periods": periods,
            "completed": now >= periods[-1]["ready"],
        }
