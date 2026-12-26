"""Review a verified product failure against one immutable creative.

The trusted adapter must authenticate the originating evidence before calling
record_failure or verify_repair. Neither operation accepts public HTTP input.
Each incident ID is also the idempotency key for an Operate repair request.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from ..db import get_pool
from .sources import SourceRefused


@dataclass(frozen=True)
class Check:
    source: str
    criterion: str
    environment: str
    build: str
    at: datetime
    passed: bool


def validate(check: Check, now: datetime) -> None:
    if (
        not check.at.tzinfo
        or check.at > now
        or type(check.passed) is not bool
        or any(
            not item.strip() or len(item) > 200
            for item in (check.criterion, check.environment, check.build)
        )
    ):
        raise SourceRefused(422, "invalid check")


def proof(incident, change: Check, test: Check, now: datetime) -> bool:
    validate(change, now)
    validate(test, now)
    return (
        change.source == "symbolic"
        and test.source == "poggle"
        and change.passed
        and test.passed
        and change.criterion == test.criterion == incident["criterion"]
        and change.environment == test.environment == incident["environment"]
        and change.build == test.build != incident["failed_build"]
        and incident["failed_at"] < change.at <= test.at
        and now - test.at <= timedelta(hours=24)
    )


async def record_failure(user: str, org: str, reference: UUID, check: Check, now: datetime) -> dict:
    validate(check, now)
    if check.source != "poggle" or check.passed:
        raise SourceRefused(422, "expected verified failure")
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if not await conn.fetchval(
            """select 1 from revenue_variant_refs v join users u on u.id=v.user_id and u.admetos_org_id=v.org_id
               where v.user_id=$1 and v.org_id=$2 and v.reference=$3 for update of v""",
            user,
            org,
            reference,
        ):
            raise SourceRefused(404, "creative not found")
        row = await conn.fetchrow(
            """insert into revenue_claim_incidents(user_id,reference,criterion,environment,failed_build,failed_at)
               values($1,$2,$3,$4,$5,$6) on conflict do nothing returning id""",
            user,
            reference,
            check.criterion,
            check.environment,
            check.build,
            check.at,
        )
        if not row:
            return {"duplicate": True}
        deals = await conn.fetch(
            """select deal from revenue_responses where user_id=$1 and reference=$2 and deal is not null
               order by deal""",
            user,
            reference,
        )
        return {
            "duplicate": False,
            "repair_id": str(row["id"]),
            "hold": str(reference),
            "flag_deals": [r["deal"] for r in deals],
        }


async def verify_repair(
    user: str, org: str, incident: UUID, change: Check, test: Check, now: datetime
) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """select i.* from revenue_claim_incidents i join revenue_variant_refs v
               on v.user_id=i.user_id and v.reference=i.reference
               join users u on u.id=v.user_id and u.admetos_org_id=v.org_id
               where i.user_id=$1 and v.org_id=$2 and i.id=$3 and i.reviewed_at is null for update of i""",
            user,
            org,
            incident,
        )
        if (
            not row
            or not proof(row, change, test, now)
            or (row["verified_at"] and test.at <= row["verified_at"])
        ):
            return False
        await conn.execute(
            "update revenue_claim_incidents set verified_at=$1, verified_build=$2 where id=$3 and user_id=$4",
            test.at,
            test.build,
            incident,
            user,
        )
        return True


async def approve(user: str, campaign: UUID, incident: UUID, build: str, now: datetime) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        saved = await conn.fetchval(
            """update revenue_claim_incidents i set reviewed_by=$1, reviewed_at=$5
               from revenue_variant_refs v join users u on u.id=v.user_id and u.admetos_org_id=v.org_id
               join ad_campaigns c on c.id=v.campaign_id and c.user_id=v.user_id
               join ad_accounts a on a.id=c.ad_account_id and a.user_id=v.user_id
               where i.user_id=$1 and v.user_id=i.user_id and v.campaign_id=$2 and v.reference=i.reference
                 and i.id=$3 and i.verified_build=$4 and i.reviewed_at is null
                 and i.verified_at between $5::timestamptz - interval '24 hours' and $5
               returning i.id""",
            user,
            campaign,
            incident,
            build,
            now,
        )
        if not saved:
            raise SourceRefused(409, "missing, stale or changed repair evidence")
        return {"reviewed": str(saved)}
