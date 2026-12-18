from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from marketer.models import CreativeBrief, Niche, PostingWindow
from marketer.repos import niches as niches_repo
from marketer.services.character_sheet import sheet_path

from ..auth import AuthCtx, CurrentUser, require_person
from ..hosted_safety import refuse_unbilled_generate

router = APIRouter()

# ElevenLabs voice ids are short alphanumeric tokens (e.g.
# "21m00Tcm4TlvDq8ikWAM"). This value is interpolated directly into a
# request URL *path* by elevenlabs_tts.synthesize
# (f"{API_BASE}/text-to-speech/{voice_id}"), so anything else — path
# separators, whitespace, percent-encoding, full URLs — is a path
# traversal / request-redirection vector. Reject it here at the only
# point untrusted input enters the field; empty string is allowed and
# means "use the deploy default".
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9]{1,40}$")


def _check_voice_id(v: str | None) -> str | None:
    if v is None or v == "":
        return v
    if not _VOICE_ID_RE.match(v):
        raise ValueError(
            "elevenlabs_voice_id must be empty or 1-40 alphanumeric characters"
        )
    return v


class DraftRequest(BaseModel):
    description: str


@router.post("/draft")
async def draft_niche_spec(
    body: DraftRequest, ctx: AuthCtx = CurrentUser
) -> dict:
    """One sentence in, a full channel spec out. The onboarding front
    door: the client shows the returned fields on a review screen so the
    user launches instead of filling a 16-field form."""
    from marketer.agents.niche_draft import draft_niche
    from marketer.repos import brand_kit as brand_kit_repo
    from marketer.repos.spend import SpendCapExceeded

    refuse_unbilled_generate()
    text = body.description.strip()
    if len(text) < 8:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="describe your channel in a sentence (at least a few words)",
        )
    # Steer the draft with the user's brand kit when they have one.
    kit = await brand_kit_repo.get(ctx.user_id)
    brand_context = brand_kit_repo.as_prompt_context(kit)
    try:
        draft = await draft_niche(text, brand_context=brand_context)
    except SpendCapExceeded as e:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED, detail=str(e)
        ) from e
    except Exception as e:  # noqa: BLE001 — surface as a clean 502
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail=f"could not draft a channel: {e}",
        ) from e
    return draft.model_dump()


class NicheCreate(BaseModel):
    title: str
    description: str
    target_audience: str
    hashtags: list[str]
    visual_style: str
    voice: str
    target_duration_sec: int
    scene_count: int
    posting_windows: list[PostingWindow]
    platforms: list[Literal["tiktok", "reels", "shorts"]]
    # Strictly positive: a zero/negative cap would trip the spend guard on
    # the very first metered call, failing every run for the niche.
    daily_spend_cap_usd: Decimal = Field(gt=0)
    image_quality: Literal["low", "medium", "high"] = "medium"
    video_resolution: Literal["480p", "720p"] = "480p"
    scene_max_duration_sec: int = 5
    tts_style_directions: str | None = None
    approve_before_post: bool = False
    character_description: str | None = None
    creative_brief: CreativeBrief | None = None
    video_provider: Literal["grok", "fal"] = "grok"
    fal_model: str = ""
    script_model: str = ""
    video_format: str = ""
    voice_provider: Literal["openai", "elevenlabs"] = "openai"
    elevenlabs_voice_id: str = ""
    music_provider: Literal["auto", "library", "generated"] = "auto"
    design_kit_id: UUID | None = None
    writing_kit_id: UUID | None = None

    @field_validator("elevenlabs_voice_id")
    @classmethod
    def _validate_elevenlabs_voice_id(cls, v: str) -> str:
        return _check_voice_id(v) or ""


class NicheUpdate(BaseModel):
    """All fields optional — partial update.

    Mirrors :class:`NicheCreate` so the web client can POST the same
    payload to either endpoint and the backend interprets unset keys
    as "leave alone".
    """

    title: str | None = None
    description: str | None = None
    target_audience: str | None = None
    hashtags: list[str] | None = None
    visual_style: str | None = None
    voice: str | None = None
    target_duration_sec: int | None = None
    scene_count: int | None = None
    posting_windows: list[PostingWindow] | None = None
    platforms: list[Literal["tiktok", "reels", "shorts"]] | None = None
    daily_spend_cap_usd: Decimal | None = Field(default=None, gt=0)
    image_quality: Literal["low", "medium", "high"] | None = None
    video_resolution: Literal["480p", "720p"] | None = None
    scene_max_duration_sec: int | None = None
    tts_style_directions: str | None = None
    approve_before_post: bool | None = None
    character_description: str | None = None
    creative_brief: CreativeBrief | None = None
    video_provider: Literal["grok", "fal"] | None = None
    fal_model: str | None = None
    script_model: str | None = None
    video_format: str | None = None
    voice_provider: Literal["openai", "elevenlabs"] | None = None
    elevenlabs_voice_id: str | None = None
    music_provider: Literal["auto", "library", "generated"] | None = None
    design_kit_id: UUID | None = None
    writing_kit_id: UUID | None = None

    @field_validator("elevenlabs_voice_id")
    @classmethod
    def _validate_elevenlabs_voice_id(cls, v: str | None) -> str | None:
        return _check_voice_id(v)


@router.get("", response_model=list[Niche])
async def list_niches(ctx: AuthCtx = CurrentUser) -> list[Niche]:
    return await niches_repo.list_for_user(ctx.user_id)


def _validate_voice_provider(voice_provider: str | None) -> None:
    """Reject configuring a voice engine that will fail every job.

    Mirrors _validate_kit_refs: better a loud 422 at save time than a
    silent per-job failure once the pipeline actually calls
    elevenlabs_tts.synthesize with no key configured."""
    if voice_provider != "elevenlabs":
        return
    from marketer.services import elevenlabs_tts

    if not elevenlabs_tts.enabled():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "voice_provider 'elevenlabs' is not available on this "
                "deploy — ELEVENLABS_API_KEY is not configured"
            ),
        )


def _validate_video_format(video_format: str | None) -> None:
    """Reject an unknown format key at the boundary.

    Storing one is worse than it looks: `formats.resolve` raises on an
    unknown key, so the niche would fail at the SCRIPTING stage of every
    future run — after ideation has already been paid for. '' is the
    legitimate "not chosen" value and resolves to the default.
    """
    if not video_format:
        return
    from marketer.formats import registry

    if registry.get_format(video_format) is None:
        known = ", ".join(f.key for f in registry.FORMATS)
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"unknown video_format '{video_format}' — known formats: {known}",
        )


async def _validate_kit_refs(
    user_id: str, design_kit_id, writing_kit_id
) -> None:
    """Reject wrong-kind or foreign kit ids loudly — resolve() would
    otherwise silently substitute the default kit."""
    from marketer.repos import kits as kits_repo

    for kit_id, kind in ((design_kit_id, "design"), (writing_kit_id, "writing")):
        if kit_id is None:
            continue
        kit = await kits_repo.get(kit_id, user_id=user_id)
        if kit is None or kit.kind != kind:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{kind}_kit_id does not reference your {kind} kit",
            )


async def _hold_agent_niche(ctx: AuthCtx, body: NicheCreate) -> None:
    """A niche an agent makes starts under the person's holds, so making a
    new one is no way around them: what it makes waits for approval before
    posting, and its spend cap is no higher than one the person already set
    (the highest cap on their live niches, and never above the account's
    own cap)."""
    if "approve_before_post" in body.model_fields_set and not body.approve_before_post:
        require_person(ctx, "turns off approval before posting")
    body.approve_before_post = True
    from marketer.repos import users as users_repo

    caps = [n.daily_spend_cap_usd for n in await niches_repo.list_for_user(ctx.user_id)]
    user = await users_repo.get(ctx.user_id)
    if user is not None and user.global_daily_cap_usd is not None:
        caps = [min(c, user.global_daily_cap_usd) for c in caps] or [user.global_daily_cap_usd]
    if not caps:
        require_person(ctx, "sets the first spend cap")
    if body.daily_spend_cap_usd > max(caps):
        require_person(ctx, "raises a spend cap")


@router.post("", response_model=Niche, status_code=status.HTTP_201_CREATED)
async def create_niche(body: NicheCreate, ctx: AuthCtx = CurrentUser) -> Niche:
    if ctx.agent_id is not None:
        await _hold_agent_niche(ctx, body)
    await _validate_kit_refs(ctx.user_id, body.design_kit_id, body.writing_kit_id)
    _validate_voice_provider(body.voice_provider)
    _validate_video_format(body.video_format)
    return await niches_repo.create(ctx.user_id, **body.model_dump())


@router.get("/{niche_id}", response_model=Niche)
async def get_niche(niche_id: UUID, ctx: AuthCtx = CurrentUser) -> Niche:
    n = await niches_repo.get(niche_id, user_id=ctx.user_id)
    if n is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return n


async def _refuse_agent_loosening(niche_id: UUID, ctx: AuthCtx, fields: dict) -> None:
    """A niche's approval rule and spend cap are the person's holds on what
    runs: an agent may tighten them, never loosen them."""
    if fields.get("approve_before_post") is None and fields.get("daily_spend_cap_usd") is None:
        return
    current = await niches_repo.get(niche_id, user_id=ctx.user_id)
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if fields.get("approve_before_post") is False and current.approve_before_post:
        require_person(ctx, "turns off approval before posting")
    cap = fields.get("daily_spend_cap_usd")
    if cap is not None and cap > current.daily_spend_cap_usd:
        require_person(ctx, "raises a spend cap")


@router.put("/{niche_id}", response_model=Niche)
async def update_niche(
    niche_id: UUID,
    body: NicheUpdate,
    ctx: AuthCtx = CurrentUser,
) -> Niche:
    """Partial update. Fields left unset are not touched."""
    # exclude_unset so omitted JSON keys (vs. explicit nulls) don't
    # clobber existing values.
    fields = body.model_dump(exclude_unset=True)
    if ctx.agent_id is not None:
        await _refuse_agent_loosening(niche_id, ctx, fields)
    await _validate_kit_refs(
        ctx.user_id, fields.get("design_kit_id"), fields.get("writing_kit_id")
    )
    if "voice_provider" in fields:
        _validate_voice_provider(fields["voice_provider"])
    if "video_format" in fields:
        _validate_video_format(fields["video_format"])
    agent = ctx.agent_id is not None
    n = await niches_repo.update(niche_id, user_id=ctx.user_id, tighten_only=agent, **fields)
    if n is None:
        if agent and await niches_repo.get(niche_id, user_id=ctx.user_id) is not None:
            # A person tightened the niche between the check and the write.
            require_person(ctx, "loosens a niche's approval or spend cap")
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return n


@router.delete("/{niche_id}", status_code=status.HTTP_204_NO_CONTENT)
async def archive_niche(niche_id: UUID, ctx: AuthCtx = CurrentUser) -> None:
    await niches_repo.archive(niche_id, user_id=ctx.user_id)


@router.get("/{niche_id}/character-sheet")
async def character_sheet_image(
    niche_id: UUID, ctx: AuthCtx = CurrentUser
) -> FileResponse:
    """The niche's generated character sheet — the face of the channel.

    404 until the first pipeline run generates it; the niche detail page
    hides the card in that case."""
    niche = await niches_repo.get(niche_id, user_id=ctx.user_id)
    if niche is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="channel not found")
    path = sheet_path(niche_id)
    if not path.exists():
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="character sheet not generated yet — run a video first",
        )
    return FileResponse(path, media_type="image/png")


class VideoEstimateBody(BaseModel):
    """Config for a one-video estimate — the same knobs the wizard shows."""

    scene_count: int = Field(default=6, ge=1, le=12)
    image_quality: Literal["low", "medium", "high"] = "medium"
    scene_max_duration_sec: int = Field(default=5, ge=1, le=15)
    target_duration_sec: int = Field(default=60, ge=15, le=90)
    video_provider: Literal["grok", "fal"] = "grok"
    fal_model: str = ""
    music_provider: Literal["auto", "library", "generated"] = "auto"


class VideoEstimateResponse(BaseModel):
    estimated_usd: str      # pre-margin — what the caps are checked against
    charge_usd: str         # margin included — what the balance is debited
    billing_enabled: bool
    margin: float


@router.post("/estimate", response_model=VideoEstimateResponse)
async def estimate_video(body: VideoEstimateBody, ctx: AuthCtx = CurrentUser) -> VideoEstimateResponse:
    """THE number. One authoritative per-video estimate — the same arithmetic
    the enqueue gate and the ledger use (portrait image tier, LLM allowance,
    music when it would actually generate). Every price the UI shows must
    come from here, never from a client-side rate card."""
    from decimal import Decimal

    from marketer.config import settings as marketer_settings
    from marketer.services.run_estimate import estimate_run_cost_usd

    est = estimate_run_cost_usd(body)
    margin = (
        Decimal(str(marketer_settings.billing_margin))
        if marketer_settings.billing_enabled
        else Decimal("1")
    )
    return VideoEstimateResponse(
        estimated_usd=str(est.quantize(Decimal("0.01"))),
        charge_usd=str((est * margin).quantize(Decimal("0.01"))),
        billing_enabled=marketer_settings.billing_enabled,
        margin=float(margin),
    )
