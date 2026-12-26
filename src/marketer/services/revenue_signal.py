"""Proven revenue as evidence for a spend decision.

When an Ads change needs a person's approval (a budget increase, an
activation), the approver should see what closed revenue stands behind the
campaign, not only how much more it will spend. This attaches the Revenue
product's proof to the approval.

Evidence, never a gate: the spend guard stays the only thing that allows or
denies money, and a failure here must not block or break the Ads path. Any
error yields ``{"status": "unavailable"}`` and is logged.
"""
from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID

from ..repos import revenue as repo
from ..revenue import engine
from ..revenue.contracts import format_urn

log = logging.getLogger(__name__)


def ad_campaign_urn(campaign_id: UUID | str) -> str:
    return format_urn("marketer", "ad_campaign", str(campaign_id))


async def inputs_changed(user_id: str, run: repo.RunRow, policy: repo.RevenuePolicy) -> bool:
    return (
        run.model != policy.attribution_model or run.window_days != policy.window_days
        or run.version != engine.ENGINE_VERSION or run.as_of > datetime.now(UTC)
        or await repo.evidence_changed(user_id, run.as_of)
    )


async def campaign_evidence(user_id: str, urn: str, *, days: int = engine.REPORT_DAYS) -> dict:
    """Use one run and one UTC interval. Touch eligibility remains independent."""
    policy = await repo.get_policy(user_id)
    run = await repo.latest_run(user_id)
    now = datetime.now(UTC)
    cutoff = run.as_of if run else now
    start, end = engine.reporting_period(cutoff, days)
    metadata = {
        "run_id": str(run.id) if run else None,
        "spend_window_days": days, "spend_currency": "USD",
        "touch_window_days": policy.window_days,
        "period_start": start.isoformat(), "period_end_exclusive": end.isoformat(),
    }
    stale = run is not None and (
        end != engine.reporting_period(now, days)[1] or await inputs_changed(user_id, run, policy)
    )
    spend = await repo.campaign_spend_minor(user_id, urn, days=days, as_of=cutoff)
    proof = engine.campaign_proof(
        campaign_urn=urn, run=run.result if run and not stale else None,
        policy=policy.engine(), spend_minor=spend, period=(start, end),
    )
    if stale:
        proof.reasons = ["attribution inputs or reporting period changed, refresh the run"]
        proof.run_as_of = cutoff.isoformat()
    return {**asdict(proof), **metadata, "needs_refresh": stale}


async def proof_for_ad_campaign(user_id: str, campaign_id: UUID | str) -> dict:
    urn = ad_campaign_urn(campaign_id)
    try:
        out = await campaign_evidence(user_id, urn)
        out.pop("conversion", None)
        return out
    except Exception:
        log.exception("revenue proof unavailable for %s", urn)
        return {"campaign_urn": urn, "status": "unavailable"}
