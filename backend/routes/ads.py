"""Ads REST surface: connected accounts, governance, campaigns (read),
approvals, and the action log. Spend-affecting mutations flow through the
safe-execute layer (added in a later phase); this module exposes the read/
manage surface plus the OAuth connect flow.

Every route is user_id-scoped. Composio calls can raise AdsDisabled, which we
surface as 409 (feature off / not configured), never a 500.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from marketer.config import settings
from marketer.repos import ad_actions, ad_approvals
from marketer.repos import ads as ads_repo
from marketer.services import ad_connections, meta_receipts
from marketer.services.ad_actions_exec import (
    AdSpendDenied,
    execute_activation,
    execute_approved_activation,
    execute_approved_budget_change,
    execute_approved_pause,
    guard_activation,
    propose_budget_change,
)
from marketer.services.ad_spend_guard import AccountGovernance, evaluate_non_budget_action
from marketer.services import composio_client
from marketer.services.revenue_signal import proof_for_ad_campaign
from marketer.services.composio_client import AdsDisabled

from ..auth import AuthCtx, CurrentUser, require_person

router = APIRouter()


# --------------------------------------------------------------------------- accounts

class ConnectBody(BaseModel):
    platform: str


@router.get("/accounts", response_model=list[ads_repo.AdAccount])
async def list_accounts(ctx: AuthCtx = CurrentUser) -> list[ads_repo.AdAccount]:
    return await ads_repo.list_accounts(ctx.user_id)


@router.post("/accounts/connect")
async def connect_account(body: ConnectBody, ctx: AuthCtx = CurrentUser) -> dict:
    try:
        return await ad_connections.start_connection(
            user_id=ctx.user_id, platform=body.platform
        )
    except AdsDisabled as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e


@router.post("/accounts/{account_id}/refresh", response_model=ads_repo.AdAccount)
async def refresh_account(
    account_id: UUID, ctx: AuthCtx = CurrentUser
) -> ads_repo.AdAccount:
    acc = await ad_connections.refresh_status(user_id=ctx.user_id, account_id=account_id)
    if acc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    return acc


@router.delete("/accounts/{account_id}", response_model=ads_repo.AdAccount)
async def disconnect_account(
    account_id: UUID, ctx: AuthCtx = CurrentUser
) -> ads_repo.AdAccount:
    acc = await ad_connections.disconnect(user_id=ctx.user_id, account_id=account_id)
    if acc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    return acc


class GovernanceBody(BaseModel):
    daily_cap_usd: Decimal | None = Field(default=None, ge=0)
    monthly_cap_usd: Decimal | None = Field(default=None, ge=0)
    killswitch: bool | None = None


def _cap_raised(current: Decimal | None, new: Decimal | None) -> bool:
    """None is no cap, so clearing a cap raises it."""
    if current is None:
        return False
    return new is None or new > current


async def _refuse_agent_loosening(account_id: UUID, ctx: AuthCtx, body: GovernanceBody) -> None:
    """An agent may tighten an ad account's limits, never loosen them: the
    caps and the kill switch are the person's holds on spend."""
    acc = await ads_repo.get_account(account_id, user_id=ctx.user_id)
    if acc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    sent = body.model_fields_set
    if "killswitch" in sent and acc.killswitch and not body.killswitch:
        require_person(ctx, "turns off the kill switch")
    for field in ("daily_cap_usd", "monthly_cap_usd"):
        if field in sent and _cap_raised(getattr(acc, field), getattr(body, field)):
            require_person(ctx, "raises an ad spend cap")


@router.patch("/accounts/{account_id}/governance", response_model=ads_repo.AdAccount)
async def set_governance(
    account_id: UUID, body: GovernanceBody, ctx: AuthCtx = CurrentUser
) -> ads_repo.AdAccount:
    kwargs: dict = {}
    if ctx.agent_id is not None:
        await _refuse_agent_loosening(account_id, ctx, body)
    if "daily_cap_usd" in body.model_fields_set:
        kwargs["daily_cap_usd"] = body.daily_cap_usd
    if "monthly_cap_usd" in body.model_fields_set:
        kwargs["monthly_cap_usd"] = body.monthly_cap_usd
    if "killswitch" in body.model_fields_set:
        kwargs["killswitch"] = body.killswitch
    agent = ctx.agent_id is not None
    acc = await ads_repo.set_account_governance(
        account_id, user_id=ctx.user_id, tighten_only=agent, **kwargs
    )
    if acc is None:
        if agent and await ads_repo.get_account(account_id, user_id=ctx.user_id) is not None:
            # A person tightened the account between the check and the write.
            require_person(ctx, "loosens an ad account's caps or kill switch")
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    # Governance changes are audited (kill-switch especially).
    await ad_actions.record(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action="account.governance", platform=acc.platform,
        target_type="ad_account", target_id=str(acc.id),
        after={
            "daily_cap_usd": str(acc.daily_cap_usd) if acc.daily_cap_usd is not None else None,
            "monthly_cap_usd": str(acc.monthly_cap_usd) if acc.monthly_cap_usd is not None else None,
            "killswitch": acc.killswitch,
        },
    )
    return acc


# --------------------------------------------------------------------------- campaigns

@router.get("/campaigns", response_model=list[ads_repo.AdCampaign])
async def list_campaigns(
    account_id: UUID | None = None, ctx: AuthCtx = CurrentUser
) -> list[ads_repo.AdCampaign]:
    return await ads_repo.list_campaigns(ctx.user_id, ad_account_id=account_id)


class CreateCampaignBody(BaseModel):
    ad_account_id: UUID
    name: str = Field(min_length=1, max_length=200)
    objective: str = Field(default="", max_length=100)
    # Intended daily budget stored on the draft. It does NOT spend until the
    # campaign is activated, which routes through the guard.
    daily_budget_usd: Decimal | None = Field(default=None, ge=0)
    niche_id: UUID | None = None


@router.post("/campaigns", response_model=ads_repo.AdCampaign, status_code=201)
async def create_campaign(
    body: CreateCampaignBody, ctx: AuthCtx = CurrentUser
) -> ads_repo.AdCampaign:
    """Create a DRAFT campaign. No spend — drafts are never on a platform until
    activated. The account must belong to the caller."""
    account = await ads_repo.get_account(body.ad_account_id, user_id=ctx.user_id)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "ad account not found")
    camp = await ads_repo.create_campaign(
        user_id=ctx.user_id, ad_account_id=body.ad_account_id, name=body.name,
        objective=body.objective, status="draft",
        daily_budget_usd=body.daily_budget_usd, niche_id=body.niche_id,
    )
    await ad_actions.record(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action="campaign.create", platform=account.platform,
        target_type="ad_campaign", target_id=str(camp.id),
        after={"name": camp.name, "objective": camp.objective},
    )
    return camp


class BudgetBody(BaseModel):
    daily_budget_usd: Decimal = Field(ge=0)


@router.post("/campaigns/{campaign_id}/budget")
async def change_budget(
    campaign_id: UUID, body: BudgetBody, ctx: AuthCtx = CurrentUser
) -> dict:
    """Change a campaign's daily budget through the safe-execute layer:
    guarded, approval-gated for large deltas, and audited. 402 on a hard deny."""
    try:
        return await propose_budget_change(
            user_id=ctx.user_id, campaign_id=campaign_id,
            new_daily_budget_usd=body.daily_budget_usd,
            actor="user", actor_email=ctx.email,
        )
    except AdSpendDenied as e:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, e.reason) from e


class StatusBody(BaseModel):
    status: str  # 'active' | 'paused' | 'ended'


@router.post("/campaigns/{campaign_id}/status")
async def change_status(
    campaign_id: UUID, body: StatusBody, ctx: AuthCtx = CurrentUser
) -> dict:
    """Activate / pause / end a campaign. Pausing/ending always allowed.
    Activation is spend-affecting: it must pass BOTH the guard's non-budget
    check (account status / kill-switch) AND the same budget guard
    ``change_budget`` uses, evaluated against the campaign's own
    ``daily_budget_usd`` against the account's caps — otherwise a large
    draft budget could go live with zero cap check and zero approval. A
    denial returns 402; a delta over the approval threshold parks an
    approval and does NOT activate until it is approved."""
    if body.status not in {"active", "paused", "ended"}:
        raise HTTPException(422, "status must be active, paused, or ended")
    camp = await ads_repo.get_campaign(campaign_id, user_id=ctx.user_id)
    if camp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "campaign not found")

    action = "campaign.activate" if body.status == "active" else f"campaign.{body.status}"
    account = await ads_repo.get_account(camp.ad_account_id, user_id=ctx.user_id)
    gov = (
        AccountGovernance(
            status=account.status, killswitch=account.killswitch,
            daily_cap_usd=account.daily_cap_usd, monthly_cap_usd=account.monthly_cap_usd,
        )
        if account
        else None
    )
    decision = evaluate_non_budget_action(account=gov, action=action)
    if not decision.allowed:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, decision.reason)

    if camp.external_campaign_id and body.status != "active":
        if body.status != "paused" or camp.status != "active":
            raise HTTPException(409, "Only an active linked campaign can be paused here")
        approval = await ad_approvals.create(
            user_id=ctx.user_id, action="campaign.paused", ad_account_id=camp.ad_account_id,
            campaign_id=camp.id, payload=meta_receipts.snapshot(camp),
            summary=f"Pause linked campaign {camp.name}", requested_by="user",
        )
        await ad_actions.record(
            user_id=ctx.user_id, actor="user", actor_email=ctx.email or "",
            action="campaign.pause.approval_requested", target_type="ad_campaign",
            target_id=str(campaign_id), after={"approval_id": str(approval.id)},
        )
        return {"status": "pending_approval", "approval_id": str(approval.id)}

    if body.status == "active":
        try:
            delta, requires_approval = await guard_activation(camp)
        except AdSpendDenied as e:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, e.reason) from e
        if requires_approval:
            approval = await ad_approvals.create(
                user_id=ctx.user_id, action="campaign.activate",
                summary=f"Activate campaign with daily budget "
                        f"${camp.daily_budget_usd or Decimal('0')}",
                dollar_delta_usd=delta, ad_account_id=camp.ad_account_id,
                campaign_id=camp.id,
                payload={**meta_receipts.snapshot(camp), "revenue_proof": await proof_for_ad_campaign(ctx.user_id, camp.id)},
                requested_by="user",
            )
            await ad_actions.record(
                user_id=ctx.user_id, actor="user", actor_email=ctx.email,
                action="campaign.activate.approval_requested",
                target_type="ad_campaign", target_id=str(campaign_id),
                dollar_delta_usd=delta, after={"approval_id": str(approval.id)},
            )
            return {"status": "pending_approval", "approval_id": str(approval.id)}

        try:
            result = await execute_activation(
                user_id=ctx.user_id,
                campaign_id=campaign_id,
                actor="user",
                actor_email=ctx.email,
            )
        except AdSpendDenied as e:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, e.reason) from e
        return result["campaign"]

    updated = await ads_repo.update_campaign(
        campaign_id, user_id=ctx.user_id, status=body.status
    )
    await ad_actions.record(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action=action, platform=account.platform if account else "",
        target_type="ad_campaign", target_id=str(campaign_id),
        after={"status": body.status},
    )
    return (updated or camp).model_dump(mode="json")


@router.get("/campaigns/{campaign_id}")
async def get_campaign(campaign_id: UUID, ctx: AuthCtx = CurrentUser) -> dict:
    camp = await ads_repo.get_campaign(campaign_id, user_id=ctx.user_id)
    if camp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "campaign not found")
    metrics = await ads_repo.campaign_metrics(campaign_id, user_id=ctx.user_id)
    return {
        "campaign": camp.model_dump(mode="json"),
        "metrics": [m.model_dump(mode="json") for m in metrics],
    }


# --------------------------------------------------------------------------- approvals

@router.get("/approvals", response_model=list[ad_approvals.AdApproval])
async def list_approvals(
    status_filter: str | None = None, ctx: AuthCtx = CurrentUser
) -> list[ad_approvals.AdApproval]:
    return await ad_approvals.list_(user_id=ctx.user_id, status=status_filter)


class DecideBody(BaseModel):
    decision: str  # 'approved' | 'rejected'


@router.post("/approvals/{approval_id}/decide", response_model=ad_approvals.AdApproval)
async def decide_approval(
    approval_id: UUID, body: DecideBody, ctx: AuthCtx = CurrentUser
) -> ad_approvals.AdApproval:
    """Decide a pending approval. Approving does not just flip the row to
    'approved' — it also EXECUTES the underlying spend change (budget
    change or campaign activation) through the safe-execute layer, so a
    human's "yes" actually takes effect instead of dead-ending. Rejecting
    never executes anything. If the re-guard at execution time denies (state
    moved since the approval was granted), the approval row stays 'approved'
    for a later retry and we surface a 402 with the reason — we never crash
    or silently drop the approved-but-unexecuted change."""
    if body.decision not in {"approved", "rejected"}:
        raise HTTPException(422, "decision must be 'approved' or 'rejected'")
    require_person(ctx, "decides spend approvals")
    decided = await ad_approvals.decide(
        approval_id, user_id=ctx.user_id, status=body.decision,
        decided_by=ctx.email or ctx.user_id,
    )
    if decided is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "approval not found or already decided"
        )
    await ad_actions.record(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action=f"approval.{body.decision}", target_type="ad_approval",
        target_id=str(decided.id), dollar_delta_usd=decided.dollar_delta_usd,
    )
    if body.decision == "approved":
        execute = (
            execute_approved_activation
            if decided.action == "campaign.activate"
            else execute_approved_pause if decided.action == "campaign.paused"
            else execute_approved_budget_change
        )
        try:
            await execute(
                user_id=ctx.user_id, approval_id=decided.id,
                actor_email=ctx.email or ctx.user_id,
            )
        except AdSpendDenied as e:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, e.reason) from e
        decided = decided.model_copy(update={"status": "executed"})
    return decided


# --------------------------------------------------------------------------- audit + overview

@router.get("/actions", response_model=list[ad_actions.AdActionEntry])
async def list_actions(
    limit: int = 100, ctx: AuthCtx = CurrentUser
) -> list[ad_actions.AdActionEntry]:
    return await ad_actions.list_(user_id=ctx.user_id, limit=min(limit, 500))


@router.get("/overview")
async def overview(ctx: AuthCtx = CurrentUser) -> dict:
    """Ads dashboard summary: spend today / 30d, active campaigns, pending
    approvals. Cheap read-only aggregation across the user's accounts."""
    accounts = await ads_repo.list_accounts(ctx.user_id)
    campaigns = await ads_repo.list_campaigns(ctx.user_id, limit=500)
    today = date.today()
    month_start = today.replace(day=1)

    spend_today = Decimal("0")
    spend_30d = Decimal("0")
    thirty_ago = today - timedelta(days=30)
    for acc in accounts:
        spend_today += await ads_repo.account_spend_on(
            acc.id, user_id=ctx.user_id, day=today
        )
        spend_30d += await ads_repo.account_spend_between(
            acc.id, user_id=ctx.user_id, start=thirty_ago, end=today
        )

    pending = await ad_approvals.list_(user_id=ctx.user_id, status="pending")
    marked_active = [c for c in campaigns if c.status == "active"]
    platform_active = [
        c for c in marked_active if (c.external_campaign_id or "").strip()
    ]
    return {
        "enabled": bool(settings.ads_enabled),
        "accounts": len(accounts),
        "active_accounts": len([a for a in accounts if a.status == "active"]),
        "campaigns": len(campaigns),
        "active_campaigns": len(platform_active),
        "marked_active_campaigns": len(marked_active),
        "spend_today_usd": str(spend_today),
        "spend_30d_usd": str(spend_30d),
        "pending_approvals": len(pending),
        "month_start": month_start.isoformat(),
        # Governance facts the UI must be able to show: whether the product
        # can actually connect on this deploy, and the human-approval line.
        "ads_enabled": composio_client.is_enabled(),
        "approval_threshold_usd": str(settings.ads_approval_threshold_usd),
    }
