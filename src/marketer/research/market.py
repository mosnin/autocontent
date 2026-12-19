"""User funded, manual company observations. Only the domain leaves Marketer."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..db import get_pool
from ..revenue import creative_insights, opportunities
from ..revenue.sources import SourceRefused

SOURCE = "treg.companies.enrich"
COST_LIMIT_MICROS = 10_000


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    domain: str = Field(max_length=253)
    campaign_id: UUID | None = None
    saved_only: bool = Field(default=False, strict=True)
    max_cost_micros: int = Field(strict=True, ge=1, le=COST_LIMIT_MICROS)

    @field_validator("domain")
    @classmethod
    def domain_only(cls, value):
        host = value.strip().lower().removeprefix("www.")
        if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
            raise ValueError("Enter a company domain without a path")
        return host


def profile_from(body, domain):
    if not isinstance(body, dict) or body.get("error"):
        return {}
    obj = body
    for name in ("data", "result", "company"):
        if isinstance(obj.get(name), dict):
            obj = obj[name]
    actual = obj.get("domain") or obj.get("website") or obj.get("company_domain")
    if (
        not isinstance(actual, str)
        or re.sub(r"^(?:https?://)?(?:www\.)?", "", actual.lower()).rstrip("/") != domain
    ):
        return {}
    fields = {}
    for key, names in {
        "name": ["name", "company_name"],
        "industry": ["industry", "industry_name"],
        "country": ["country", "country_code"],
        "size": ["size", "employee_count", "employees", "headcount", "employee_range"],
    }.items():
        for name in names:
            value = obj.get(name)
            if type(value) in (str, int) and re.fullmatch(
                r"[\w &+.,()/'’–-]{1,100}", str(value).strip()
            ):
                fields[key] = str(value).strip()
                break
    return fields


def amount(value):
    if value is None:
        return None
    if not re.fullmatch("[0-9]{1,14}", value):
        raise SourceRefused(502, "Invalid Treg receipt")
    return int(value)


async def fetch_company(user, request, token):
    if not re.fullmatch(r"[!-~]{8,512}", token):
        raise SourceRefused(422, "Provide your Treg token for this lookup")
    key = sha256(f"{user}:{request.request_id}:{SOURCE}".encode()).hexdigest()
    headers = {
        "X-Treg-Token": token,
        "X-Treg-Route-Max-Cost": f"{request.max_cost_micros / 1_000_000:.6f}",
        "Idempotency-Key": key,
    }
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            response = await client.post(
                "https://treg.to/call/" + SOURCE, headers=headers, json={"domain": request.domain}
            )
    except httpx.HTTPError:
        raise SourceRefused(
            503, "Treg did not confirm this request. Retry with the same request ID."
        ) from None
    if response.status_code == 402:
        raise SourceRefused(402, "Check your Treg balance and lookup limit")
    if not response.is_success or response.headers.get("X-Treg-Error") == "1":
        raise SourceRefused(
            502, "Treg could not complete this lookup. Check your token and domain."
        )
    call = response.headers.get("X-Treg-Call-Id", "")
    if not re.fullmatch("[a-zA-Z0-9_.:-]{1,180}", call) or token in call:
        raise SourceRefused(502, "Missing or invalid Treg call receipt")
    cost = amount(response.headers.get("X-Treg-Cost-Micro"))
    original = amount(response.headers.get("X-Treg-Original-Cost-Micro"))
    if max(cost or 0, original or 0) > request.max_cost_micros:
        raise SourceRefused(502, "Check the receipt in Treg before continuing")
    try:
        fields = profile_from(response.json(), request.domain)
    except ValueError:
        fields = {}
    return (
        call,
        original if original is not None else cost,
        {k: v for k, v in fields.items() if token not in v},
    )


def decode(row):
    data = row["profile"]
    return json.loads(data) if isinstance(data, str) else data


def analysis(row, previous, report, now):
    profile = decode(row)
    expires = row["observed_at"] + timedelta(days=30)
    prior = decode(previous) if previous else {}
    differences = {
        k: {"previous": prior[k], "current": v}
        for k, v in profile.items()
        if k in prior and prior[k] != v
    }
    patterns = report["recurring"] if report else []
    held = bool(report and report["claim_reviews"])
    experiment = None
    if patterns and not held:
        experiment = creative_insights.EXPERIMENTS.get(patterns[0]["objection"])
    return dict(
        domain=row["domain"],
        source=row["source"],
        profile=profile,
        call_id=row["call_id"],
        cost_micros=row["cost_micros"],
        observed_at=row["observed_at"],
        expires_at=expires,
        state="stale" if now >= expires else "observed" if profile else "unverified",
        changes=differences,
        previous_observation=previous["observed_at"] if previous else None,
        objections=patterns,
        claim_hold=held,
        proposed_test=experiment,
        cohort={k: report[k] for k in ("start", "end_exclusive", "qualified")} if report else None,
    )


async def lookup(user: str, request: Lookup, token: str) -> dict:
    # Check campaign scope before initiating any billable work. Keep objections
    # current on replay so withdrawals and claim holds are respected.
    report = (
        await opportunities.report(user, request.campaign_id, datetime.now(UTC))
        if request.campaign_id
        else None
    )
    pool = await get_pool()
    sql = "select * from market_observations where user_id=$1 and request_id=$2"
    if request.saved_only:
        row = await pool.fetchrow(
            """select * from market_observations where user_id=$1 and domain=$2
            and campaign_id is not distinct from $3 order by observed_at desc limit 1""",
            user,
            request.domain,
            request.campaign_id,
        )
        if not row:
            raise SourceRefused(404, "No saved observation for this company in this view")
    else:
        row = await pool.fetchrow(sql, user, request.request_id)
    if not row:
        call, cost, fields = await fetch_company(user, request, token)
        await pool.execute(
            """insert into market_observations
            (user_id,request_id,campaign_id,domain,source,call_id,cost_micros,profile)
            values ($1,$2,$3,$4,$5,$6,$7,$8)
            on conflict (user_id,request_id) do nothing""",
            user,
            request.request_id,
            request.campaign_id,
            request.domain,
            SOURCE,
            call,
            cost,
            json.dumps(fields),
        )
        row = await pool.fetchrow(sql, user, request.request_id)
    if row["domain"] != request.domain or row["campaign_id"] != request.campaign_id:
        raise SourceRefused(409, "This request ID belongs to another lookup")
    previous = await pool.fetchrow(
        """select profile,observed_at from market_observations
        where user_id=$1 and domain=$2 and campaign_id is not distinct from $3 and observed_at<$4
        and profile <> '{}'::jsonb order by observed_at desc limit 1""",
        user,
        request.domain,
        request.campaign_id,
        row["observed_at"],
    )
    return analysis(row, previous, report, datetime.now(UTC))
