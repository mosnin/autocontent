"""Campaigns: orchestrate Studio + Press + Ads lanes against a window
and a content-credit budget.

- GET    /api/v1/campaigns                    — list
- POST   /api/v1/campaigns                    — create (draft)
- GET    /api/v1/campaigns/{id}               — detail + overview rollup
- PATCH  /api/v1/campaigns/{id}               : set goal, audience, channels
- GET    /api/v1/campaigns/{id}/audience      : run the audience on the Graph
- POST   /api/v1/campaigns/{id}/start|pause   — lifecycle
- POST   /api/v1/campaigns/{id}/items         — add a lane
- PATCH  /api/v1/campaigns/{id}/items/{item}  — enable/disable a lane
- DELETE /api/v1/campaigns/{id}/items/{item}  — remove a lane

Lane refs are validated against the caller's own resources (their niche
or their ad campaign) — no cross-tenant references.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, StrictInt, field_validator, model_validator

from marketer import campaign_audience, campaign_plan
from marketer.campaign_plan import AudienceQuery, CampaignGoal, Money
from marketer.models import Campaign, CampaignItem
from marketer import admetos_outbox
from marketer.repos import campaigns as campaigns_repo
from marketer.repos import studio_assets as studio_repo
from marketer.repos import niches as niches_repo

from ..auth import AuthCtx, CurrentUser

router = APIRouter()


def _channels(v: list[str] | None) -> list[str] | None:
    return None if v is None else campaign_plan.normalize_channels(v)


class CampaignCreate(BaseModel):
    request_id: UUID | None = None
    name: str = Field(min_length=1, max_length=120)
    objective: str = ""
    # The budget, once: dollars (budget_usd) or integer minor units
    # (budget_minor, with its currency).
    budget_usd: Decimal | None = Field(default=None, gt=0)
    budget_minor: StrictInt | None = Field(default=None, gt=0)
    currency: Literal["USD"] = campaign_plan.CURRENCY
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    goal: CampaignGoal | None = None
    audience: AudienceQuery | None = None
    channels: list[str] | None = None

    _norm_channels = field_validator("channels")(_channels)

    @model_validator(mode="after")
    def _one_budget(self) -> "CampaignCreate":
        if (self.budget_usd is None) == (self.budget_minor is None):
            raise ValueError("give the budget once: budget_usd or budget_minor")
        if self.budget_usd is not None and self.budget_usd != self.budget_usd.quantize(Decimal("0.01")):
            raise ValueError("budget_usd is whole cents")
        return self


class CampaignPlanPatch(BaseModel):
    """Only the fields sent change; null clears a goal or an audience."""

    goal: CampaignGoal | None = None
    audience: AudienceQuery | None = None
    channels: list[str] | None = None

    _norm_channels = field_validator("channels")(_channels)


class ItemCreate(BaseModel):
    kind: Literal["video", "article", "ad", "image"]
    ref_id: UUID
    cadence_per_week: int = Field(default=3, ge=1, le=56)


class ItemPatch(BaseModel):
    enabled: bool


class CreativeRef(BaseModel):
    id: UUID
    urn: str
    kind: str
    status: str
    verdict: str | None = None
    variant_of: UUID | None = None


class CampaignStart(BaseModel):
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class CampaignOverview(BaseModel):
    campaign: Campaign
    launch_revision: str
    items: list[CampaignItem]
    spent_usd: Decimal
    videos_total: int
    articles_total: int
    # The same budget and spend in integer minor units, and the creative
    # (Studio assets) made for the campaign.
    budget: Money | None = None
    spent: Money | None = None
    creative: list[CreativeRef] = Field(default_factory=list)


@router.get("", response_model=list[Campaign])
async def list_campaigns(ctx: AuthCtx = CurrentUser, request_id: UUID | None = None) -> list[Campaign]:
    if request_id is None:
        return await campaigns_repo.list_for_user(ctx.user_id)
    return await campaigns_repo.list_for_user(ctx.user_id, request_id=request_id)


@router.post("", response_model=Campaign, status_code=status.HTTP_201_CREATED)
async def create_campaign(
    body: CampaignCreate, ctx: AuthCtx = CurrentUser
) -> Campaign:
    # Normalize naive datetimes to UTC so mixed aware/naive input can't
    # TypeError inside the comparison (a 500) or skew the runner's gates.
    data = body.model_dump(exclude={"budget_minor", "currency", "goal", "audience", "channels"})
    data["budget_usd"] = body.budget_usd if body.budget_usd is not None \
        else campaign_plan.from_minor(body.budget_minor)  # type: ignore[arg-type]
    if body.goal is not None:
        data["goal"] = body.goal.model_dump(mode="json")
    if body.audience is not None:
        data["audience"] = body.audience.stored()
    if body.channels:
        data["channels"] = body.channels
    for key in ("starts_at", "ends_at"):
        dt = data[key]
        if dt is not None and dt.tzinfo is None:
            data[key] = dt.replace(tzinfo=timezone.utc)
    if data["ends_at"] is not None and data["starts_at"] is not None \
            and data["ends_at"] <= data["starts_at"]:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail="ends_at must be after starts_at"
        )
    if body.request_id is None:
        data.pop("request_id")
    try:
        return await campaigns_repo.create(user_id=ctx.user_id, **data)
    except campaigns_repo.CampaignRequestConflict as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Request ID already used. Check the existing campaign."
        ) from exc


@router.get("/{campaign_id}", response_model=CampaignOverview)
async def get_campaign(
    campaign_id: UUID, ctx: AuthCtx = CurrentUser
) -> CampaignOverview:
    campaign = await campaigns_repo.get(campaign_id, user_id=ctx.user_id)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    items = await campaigns_repo.list_items(campaign_id, user_id=ctx.user_id)
    spent = await campaigns_repo.spent_usd(campaign_id, user_id=ctx.user_id)
    counts = await campaigns_repo.work_counts(campaign_id, user_id=ctx.user_id)
    creative = await studio_repo.campaign_creative(campaign_id, user_id=ctx.user_id)
    return CampaignOverview(
        campaign=campaign,
        launch_revision=campaigns_repo.launch_revision(campaign, items),
        items=items,
        spent_usd=spent,
        videos_total=sum(v["total"] for v in counts["video"].values()),
        articles_total=sum(a["total"] for a in counts["article"].values()),
        budget=campaign_plan.money(campaign.budget_usd),
        spent=campaign_plan.money(spent),
        creative=[CreativeRef(urn=admetos_outbox.urn("asset", c["id"]), **c) for c in creative],
    )


@router.patch("/{campaign_id}", response_model=Campaign)
async def update_campaign(
    campaign_id: UUID, body: CampaignPlanPatch, ctx: AuthCtx = CurrentUser
) -> Campaign:
    sent = body.model_fields_set
    kwargs: dict = {}
    if "goal" in sent:
        kwargs["goal"] = body.goal.model_dump(mode="json") if body.goal else None
    if "audience" in sent:
        kwargs["audience"] = body.audience.stored() if body.audience else None
    if "channels" in sent:
        kwargs["channels"] = body.channels or []
    campaign = await campaigns_repo.update_plan(campaign_id, user_id=ctx.user_id, **kwargs)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return campaign


@router.get("/{campaign_id}/audience")
async def run_campaign_audience(campaign_id: UUID, ctx: AuthCtx = CurrentUser) -> dict:
    """The campaign's audience as the Admetos Graph answers it now. 409 when
    the campaign has no audience, 503 when the Graph cannot be asked."""
    campaign = await campaigns_repo.get(campaign_id, user_id=ctx.user_id)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if not campaign.audience:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="this campaign has no audience")
    org_id = await campaign_audience.org_for(ctx.user_id)
    try:
        answer = await campaign_audience.run(campaign.audience, org_id=org_id)
    except campaign_audience.AudienceUnavailable as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)) from None
    except campaign_audience.AudienceError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(e)) from None
    return {"campaign_id": str(campaign_id), "query": campaign.audience, "graph": answer}


@router.post("/{campaign_id}/start", response_model=Campaign)
async def start_campaign(
    campaign_id: UUID, ctx: AuthCtx = CurrentUser, body: CampaignStart | None = None
) -> Campaign:
    campaign = await campaigns_repo.get(campaign_id, user_id=ctx.user_id)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if campaign.status == "completed":
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="completed campaigns cannot restart"
        )
    try:
        updated = await campaigns_repo.set_status(
            campaign_id, user_id=ctx.user_id, status="running",
            expected_revision=body.expected_revision if body is not None else None,
        )
    except campaigns_repo.StaleCampaign as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Campaign changed. Review the latest plan and budget before starting.",
        ) from exc
    if updated is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return updated


@router.post("/{campaign_id}/pause", response_model=Campaign)
async def pause_campaign(campaign_id: UUID, ctx: AuthCtx = CurrentUser) -> Campaign:
    campaign = await campaigns_repo.get(campaign_id, user_id=ctx.user_id)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if campaign.status != "running":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="campaign is not running")
    return await campaigns_repo.set_status(
        campaign_id, user_id=ctx.user_id, status="paused"
    )


@router.post(
    "/{campaign_id}/items",
    response_model=CampaignItem,
    status_code=status.HTTP_201_CREATED,
)
async def add_item(
    campaign_id: UUID, body: ItemCreate, ctx: AuthCtx = CurrentUser
) -> CampaignItem:
    campaign = await campaigns_repo.get(campaign_id, user_id=ctx.user_id)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    # Lane refs must belong to the caller.
    if body.kind in ("video", "article", "image"):
        if await niches_repo.get(body.ref_id, user_id=ctx.user_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="channel not found")
    else:  # ad
        from marketer.repos import ads as ads_repo

        if await ads_repo.get_campaign(body.ref_id, user_id=ctx.user_id) is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, detail="ad campaign not found"
            )

    return await campaigns_repo.add_item(
        campaign_id=campaign_id, user_id=ctx.user_id,
        kind=body.kind, ref_id=body.ref_id,
        cadence_per_week=body.cadence_per_week,
    )


@router.patch("/{campaign_id}/items/{item_id}", response_model=CampaignItem)
async def patch_item(
    campaign_id: UUID, item_id: UUID, body: ItemPatch, ctx: AuthCtx = CurrentUser
) -> CampaignItem:
    # Scoped in SQL: a wrong-campaign item id must not be mutated and
    # then 404'd — the WHERE clause rejects it before any state change.
    item = await campaigns_repo.set_item_enabled(
        item_id, user_id=ctx.user_id, enabled=body.enabled,
        campaign_id=campaign_id,
    )
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return item


@router.delete(
    "/{campaign_id}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_item(
    campaign_id: UUID, item_id: UUID, ctx: AuthCtx = CurrentUser
) -> None:
    if not await campaigns_repo.remove_item(item_id, user_id=ctx.user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
