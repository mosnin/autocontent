"""Consent, identity and a unique campaign touch from signed Scalar reports."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from ..admetos_bus import OPPORTUNITY_TYPES
from ..db import get_pool
from .contracts import parse_urn, subject_problem
from .sources import SourceRefused, verify_admetos_signature

COHORT_DAYS = 30
FOLLOWUP_DAYS = 7


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["attribution"]
    granted: StrictBool
    policyVersion: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    responseId: UUID
    reference: UUID
    occurredAt: str
    contact: str
    consent: Grant


class Review(Receipt):
    revision: StrictInt = Field(ge=1, le=2147483647)
    decision: Literal["qualified", "pending", "disqualified"]
    qualifiedAt: str | None
    objection: Literal["price", "timing", "authority", "trust", "product", "other"] | None


def instant(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value
    ):
        raise SourceRefused(422, "expected a timestamp with a UTC offset")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise SourceRefused(422, "invalid timestamp") from exc


def parse_receipt(body: bytes, signature: str | None, secrets: list[str], *, now: datetime):
    verify_admetos_signature(signature, body, secrets, now=now.timestamp())
    try:
        event = json.loads(body)
        if not isinstance(event, dict) or event.get("specversion") != "1.0" or event.get("source") != "adm://scalar":
            raise SourceRefused(422, "invalid Scalar envelope")
        if event.get("type") not in OPPORTUNITY_TYPES or not all(
            isinstance(event.get(key), str) and 0 < len(event[key]) <= 256 for key in ("id", "orgid", "subject")
        ):
            raise SourceRefused(422, "missing event identifiers")
        model = Receipt if event["type"] == OPPORTUNITY_TYPES[0] else Review
        data = model.model_validate(event.get("data"))
    except (ValidationError, ValueError, TypeError) as exc:
        raise SourceRefused(422, "invalid response evidence") from exc
    contact = parse_urn(data.contact)
    if (not contact or contact.app != "scalar" or contact.kind != "contact"
            or subject_problem(data.contact) or not data.consent.granted):
        raise SourceRefused(422, "expected an opaque Scalar contact and explicit attribution permission")
    occurred, observed = instant(data.occurredAt), instant(event.get("time"))
    if not occurred <= observed <= now:
        raise SourceRefused(422, "invalid event chronology")
    if isinstance(data, Review):
        deal = parse_urn(event["subject"])
        if not deal or deal.app != "scalar" or deal.kind != "deal":
            raise SourceRefused(422, "invalid opportunity reference")
        if data.decision == "qualified":
            if not occurred <= instant(data.qualifiedAt) <= observed:
                raise SourceRefused(422, "qualification must follow the response")
        elif data.qualifiedAt is not None:
            raise SourceRefused(422, "unqualified review has a qualification time")
    elif event["subject"] != data.contact:
        raise SourceRefused(422, "contact mismatch")
    return event, data


# Keep provider updates separate. The same creative with revised copy gets a new reference.
_VARIANTS = """
    select c.id as creative_id, a.id as campaign_id, a.name as campaign,
           coalesce(nullif(left(c.headline, 100), ''), c.kind) as label,
           u.admetos_org_id as org_id,
           encode(sha256(convert_to(jsonb_build_array(c.kind, c.headline, c.body, c.cta,
             c.media_path, c.source_job_id, c.source_article_id)::text, 'UTF8')), 'hex') as fingerprint
      from ad_creatives c
      join ad_campaigns a on a.id = c.campaign_id and a.user_id = c.user_id
      join ad_accounts aa on aa.id = a.ad_account_id and aa.user_id = a.user_id
      join users u on u.id = a.user_id
     where c.user_id = $1 and nullif(u.admetos_org_id, '') is not null
"""


async def variants(user: str) -> list[dict]:
    pool = await get_pool()
    rows = await pool.fetch(
        "with candidates as (" + _VARIANTS + """
        ) select c.creative_id, c.campaign_id, c.campaign, c.label, c.fingerprint, v.reference
          from candidates c left join revenue_variant_refs v on v.user_id = $1
             and v.campaign_id = c.campaign_id and v.creative_id = c.creative_id
             and v.org_id = c.org_id and v.fingerprint = c.fingerprint
          order by c.campaign, c.label, c.creative_id""", user)
    return [dict(row) for row in rows]


async def issue(user: str, campaign: UUID, creative: UUID, fingerprint: str) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow(
        "with candidates as (" + _VARIANTS + """
        ) insert into revenue_variant_refs(user_id,org_id,campaign_id,creative_id,label,fingerprint)
          select $1, org_id, campaign_id, creative_id, label, fingerprint from candidates
          where campaign_id=$2 and creative_id=$3 and fingerprint=$4
          on conflict(user_id,org_id,campaign_id,creative_id,fingerprint)
          do update set label=excluded.label
          returning reference, campaign_id, creative_id, issued_at""", user, campaign, creative, fingerprint)
    if not row:
        raise SourceRefused(409, "creative unavailable or changed, refresh before issuing")
    return dict(row)


async def _touch(conn, user: str, campaign: UUID, data: Receipt, occurred: datetime):
    """A form can explicitly grant attribution. Never supersede a refusal."""
    prior = await conn.fetchval(
        """select state from revenue_consents where user_id=$1 and subject=$2
           and purpose='attribution' and captured_at <= $3
           order by captured_at desc, (state <> 'granted') desc, id desc limit 1""",
        user, data.contact, occurred)
    if prior is not None and prior != "granted":
        raise SourceRefused(409, "attribution permission changed")
    if prior is None:
        await conn.execute(
            """insert into revenue_consents(user_id, subject, purpose, state, policy_version, captured_at)
               values ($1,$2,'attribution','granted',$3,$4)""",
            user, data.contact, data.consent.policyVersion, occurred)
    touch_id = await conn.fetchval(
        """insert into revenue_touches(user_id,subject,campaign_urn,channel,occurred_at,fields,idempotency_key)
           values ($1,$2,$3,'ads',$4,$5::jsonb,$6)
           on conflict(user_id,idempotency_key) do nothing returning id""",
        user, data.contact, f"urn:admetos:marketer:ad_campaign:{campaign}", occurred,
        json.dumps({"utm_content": str(data.reference)}), f"scalar-response:{data.responseId}")
    if not touch_id:
        raise SourceRefused(409, "response key already used")
    await conn.execute(
        """insert into revenue_responses(user_id,receipt,reference,contact,policy,occurred_at,touch_id)
           values ($1,$2,$3,$4,$5,$6,$7)""",
        user, data.responseId, data.reference, data.contact, data.consent.policyVersion, occurred, touch_id)


async def ingest(user: str, event: dict, data: Receipt) -> dict:
    """Serialize the receipt, contact consent and deal binding under the owning account."""
    pool = await get_pool()
    review = isinstance(data, Review)
    observed, occurred = instant(event["time"]), instant(data.occurredAt)
    revision = data.revision if review else 0
    canonical = [event["type"], event["subject"], event["time"], event["orgid"], event["data"]]
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    async with pool.acquire() as conn, conn.transaction():
        # Also recheck workspace ownership after webhook routing.
        owner = await conn.fetchval(
            "select id from users where id=$1 and admetos_org_id=$2 for update", user, event["orgid"])
        if not owner:
            raise SourceRefused(409, "workspace changed")
        campaign = await conn.fetchval(
            """select campaign_id from revenue_variant_refs where user_id=$1 and org_id=$2
               and reference=$3 and issued_at <= $4""",
            user, event["orgid"], data.reference, occurred)
        if not campaign:
            return {"accepted": False, "ignored": "unknown or ineligible campaign reference"}
        prior = await conn.fetch(
            """select fingerprint from revenue_opportunity_events where user_id=$1
               and (event_id=$2 or (receipt=$3 and revision=$4))""",
            user, event["id"], data.responseId, revision)
        if prior:
            if len(prior) != 1 or prior[0]["fingerprint"] != digest:
                raise SourceRefused(409, "conflicting delivery or revision")
            return {"accepted": True, "duplicate": True}
        existing = await conn.fetchrow(
            """select reference,contact,policy,occurred_at,deal from revenue_responses
               where user_id=$1 and receipt=$2""", user, data.responseId)
        if existing and (str(existing["reference"]), existing["contact"], existing["policy"], existing["occurred_at"]) != (
            str(data.reference), data.contact, data.consent.policyVersion, occurred
        ):
            raise SourceRefused(409, "response binding changed")
        refused = await conn.fetchval(
            """with choices as (select state,captured_at,id from revenue_consents
               where user_id=$1 and subject=$2 and purpose='attribution')
               select coalesce((select state <> 'granted' from choices where captured_at <= $3
                      order by captured_at desc,(state <> 'granted') desc,id desc limit 1),false)
                  or exists(select 1 from choices where captured_at > $3 and state <> 'granted')""",
            user, data.contact, occurred)
        if refused:
            return {"accepted": False, "ignored": "attribution permission unavailable"}
        if not existing:
            await _touch(conn, user, campaign, data, occurred)
        if review:
            deal = event["subject"]
            taken = await conn.fetchval(
                """select exists(select 1 from revenue_responses
                   where user_id=$1 and deal=$2 and receipt <> $3)""", user, deal, data.responseId)
            if taken or (existing and existing["deal"] not in (None, deal)):
                raise SourceRefused(409, "opportunity already bound")
            await conn.execute(
                "update revenue_responses set deal=$3 where user_id=$1 and receipt=$2",
                user, data.responseId, deal)
        await conn.execute(
            """insert into revenue_opportunity_events
                (user_id,event_id,fingerprint,receipt,revision,decision,objection,qualified_at,observed_at)
               values ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
            user, event["id"], digest, data.responseId, revision, data.decision if review else "received",
            data.objection if review else None, instant(data.qualifiedAt) if review and data.qualifiedAt else None, observed)
    return {"accepted": True, "duplicate": False}


def cohort_days(now: datetime) -> tuple[datetime, datetime]:
    end = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    end -= timedelta(days=FOLLOWUP_DAYS)
    return end - timedelta(days=COHORT_DAYS), end


def cost(spend: Decimal, days: int, qualified: int, tracked: bool) -> tuple[int | None, str]:
    """Cents per current, distinct, timely qualification. Never estimate per creative spend."""
    if not tracked:
        return None, "Tracking started during or after the cohort"
    if days != COHORT_DAYS:
        return None, "Incomplete daily spend"
    if spend < 0:
        return None, "Spend requires reconciliation"
    if not qualified:
        return None, "No qualified opportunities"
    return int((spend * 100 / qualified).quantize(Decimal(1), rounding=ROUND_HALF_UP)), "Measured"


async def report(user: str, campaign: UUID, now: datetime) -> dict:
    """Current decisions on a mature response cohort. No allocation of campaign costs to variants."""
    start, end = cohort_days(now)
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        org = await conn.fetchval(
            """select u.admetos_org_id from users u join ad_campaigns c on c.user_id=u.id
               join ad_accounts a on a.id=c.ad_account_id and a.user_id=u.id
               where u.id=$1 and c.id=$2""", user, campaign)
        if not org:
            raise SourceRefused(404, "connected campaign not found")
        spend = await conn.fetchrow(
            """select count(distinct date) as days, coalesce(sum(spend_usd),0) as total
               from ad_metrics_daily where user_id=$1 and campaign_id=$2
                 and ad_account_id=(select ad_account_id from ad_campaigns where user_id=$1 and id=$2)
                 and date >= $3::date and date < $4::date""", user, campaign, start.date(), end.date())
        rows = await conn.fetch(
            """with refs as (
                 select reference,creative_id,label,issued_at,fingerprint from revenue_variant_refs
                 where user_id=$1 and org_id=$2 and campaign_id=$3
               ), eligible as (
                 select r.reference, r.receipt, r.occurred_at, r.contact, r.deal,
                        ev.decision, ev.objection, ev.qualified_at
                 from revenue_responses r join refs f on f.reference=r.reference
                 join revenue_touches t on t.id=r.touch_id and t.user_id=r.user_id and t.subject=r.contact
                 left join lateral (
                   select decision, objection, qualified_at from revenue_opportunity_events e
                   where e.user_id=r.user_id and e.receipt=r.receipt
                   order by revision desc limit 1
                 ) ev on true
                 where r.user_id=$1 and r.occurred_at >= $4 and r.occurred_at <= $6
                   and (select state from revenue_consents c where c.user_id=$1
                        and c.subject=r.contact and c.purpose='attribution' and c.captured_at <= r.occurred_at
                        order by c.captured_at desc,(state <> 'granted') desc,id desc limit 1)='granted'
                   and not exists(select 1 from revenue_consents c where c.user_id=$1
                        and c.subject=r.contact and c.purpose='attribution' and c.state <> 'granted'
                        and c.captured_at >= r.occurred_at and c.captured_at <= $6)
               )
               select f.reference,f.creative_id,f.label,f.issued_at,f.fingerprint,
                      count(e.receipt) filter (where e.occurred_at < $5) as responses,
                      count(e.receipt) filter (where e.occurred_at >= $5) as maturing,
                      count(distinct e.deal) filter (where e.occurred_at < $5 and e.decision='qualified'
                         and e.qualified_at >= e.occurred_at
                         and e.qualified_at < e.occurred_at + $7::int * interval '24 hours') as qualified,
                      count(distinct e.deal) filter (where e.occurred_at < $5 and e.decision='qualified'
                         and e.qualified_at >= e.occurred_at + $7::int * interval '24 hours') as late,
                      count(e.receipt) filter (where e.occurred_at < $5 and e.decision='disqualified') as disqualified,
                      count(e.receipt) filter (where e.occurred_at < $5 and e.objection is not null) as objections
               from refs f left join eligible e on e.reference=f.reference
               group by f.reference,f.creative_id,f.label,f.issued_at,f.fingerprint
               order by f.issued_at,f.reference""",
            user, org, campaign, start, end, now, FOLLOWUP_DAYS)
        repeated = await conn.fetch(
            """select e.objection, count(distinct r.contact) as buyers
               from revenue_responses r join revenue_variant_refs v
                 on v.user_id=r.user_id and v.reference=r.reference
               join lateral (select objection from revenue_opportunity_events e
                 where e.user_id=r.user_id and e.receipt=r.receipt order by revision desc limit 1) e on true
               where r.user_id=$1 and v.org_id=$2 and v.campaign_id=$3 and e.objection is not null
                 and r.occurred_at >= $4 and r.occurred_at < $5
                 and (select state from revenue_consents c where c.user_id=$1
                      and c.subject=r.contact and c.purpose='attribution' and c.captured_at <= r.occurred_at
                      order by c.captured_at desc,(state <> 'granted') desc,id desc limit 1)='granted'
                 and not exists(select 1 from revenue_consents c where c.user_id=$1
                      and c.subject=r.contact and c.purpose='attribution' and c.state <> 'granted'
                      and c.captured_at >= r.occurred_at and c.captured_at <= $6)
               group by e.objection having count(distinct r.contact) >= 2
               order by buyers desc,e.objection""",
            user, org, campaign, start, end, now)
    total = Decimal(str(spend["total"]))
    qualified = sum(row["qualified"] for row in rows)
    amount, reason = cost(total, spend["days"], qualified, any(row["issued_at"] <= start for row in rows))
    return {
        "campaign_id": str(campaign), "start": start.isoformat(), "end_exclusive": end.isoformat(),
        "followup_days": FOLLOWUP_DAYS, "spend_days": spend["days"],
        "spend_cents": int((total * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)),
        "qualified": qualified, "cost_per_qualified_cents": amount, "status": reason,
        "variants": [dict(r) for r in rows], "recurring": [dict(r) for r in repeated],
    }
