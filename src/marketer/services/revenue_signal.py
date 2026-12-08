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
from uuid import UUID

from ..repos import revenue as repo
from ..revenue import engine
from ..revenue.contracts import format_urn

log = logging.getLogger(__name__)


def ad_campaign_urn(campaign_id: UUID | str) -> str:
    return format_urn("marketer", "ad_campaign", str(campaign_id))


async def proof_for_ad_campaign(user_id: str, campaign_id: UUID | str) -> dict:
    urn = ad_campaign_urn(campaign_id)
    try:
        policy = await repo.get_policy(user_id)
        run = await repo.latest_run(user_id)
        spend = await repo.campaign_spend_minor(user_id, urn, days=policy.window_days)
        proof = engine.campaign_proof(
            campaign_urn=urn, run=run.result if run else None,
            policy=policy.engine(), spend_minor=spend,
        )
    except Exception:  # noqa: BLE001 - evidence must never break the money path
        log.exception("revenue proof unavailable for %s", urn)
        return {"campaign_urn": urn, "status": "unavailable"}
    out = asdict(proof)
    out.pop("conversion", None)
    out["run_id"] = str(run.id) if run else None
    return out
