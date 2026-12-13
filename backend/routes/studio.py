"""The Studio: generate images, video, voice and copy through one port.

- GET  /api/v1/studio/providers               which kinds this deployment can make
- POST /api/v1/studio/assets                  generate (202; a worker runs it)
- GET  /api/v1/studio/assets                  list, optionally one campaign's
- GET  /api/v1/studio/assets/{id}             one asset, with its variants' readings
- POST /api/v1/studio/assets/{id}/grade       grade its variants on recorded numbers
- POST /api/v1/studio/assets/{id}/post        record the posted video that used it

Every asset records its prompt, model, provider and cost in integer minor
units. A ready image, video or voice is filed in the media library, and its
``media_url`` downloads the bytes through the library's owner-scoped route
(``GET /api/v1/library/{media_asset_id}/media``). A kind with no configured provider answers 503 and writes nothing.
Everything is scoped to the caller: another account's asset is not found.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from marketer import admetos_outbox
from marketer.repos import studio_assets as repo
from marketer.studio import adapters as studio_adapters
from marketer.studio import service as studio
from marketer.studio import variants
from marketer.studio.port import GenerationRefused, NotConfigured

from ..auth import AuthCtx, CurrentUser
from ..hosted_safety import refuse_if_flag_off, refuse_unbilled_generate

router = APIRouter()


class GenerateBody(BaseModel):
    kind: Literal["image", "video", "voice", "copy"]
    prompt: str = Field(min_length=1, max_length=studio.MAX_PROMPT_CHARS)
    provider: str | None = Field(default=None, max_length=32)
    campaign_id: UUID | None = None
    variant_of: UUID | None = None
    source_asset_id: UUID | None = None
    voice: str = Field(default="", max_length=64)


class PostBody(BaseModel):
    job_id: UUID


class StudioAsset(BaseModel):
    id: UUID
    urn: str
    kind: str
    provider: str
    model: str
    prompt: str
    status: str
    error: str | None = None
    cost_minor: int
    currency: str
    campaign_id: UUID | None = None
    variant_of: UUID | None = None
    output_text: str | None = None
    has_file: bool = False
    media_asset_id: UUID | None = None
    media_url: str | None = None
    job_id: UUID | None = None
    published_at: datetime | None = None
    verdict: str | None = None
    graded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def _out(row: dict[str, Any]) -> StudioAsset:
    data = {k: v for k, v in row.items() if k in StudioAsset.model_fields}
    media = row.get("media_asset_id")
    return StudioAsset(urn=admetos_outbox.urn("asset", row["id"]),
                       has_file=bool(row.get("output_path")),
                       media_url=f"/api/v1/library/{media}/media" if media else None, **data)


def _dispatch(user_id: str, asset_id: str) -> None:
    import modal

    modal.Function.from_name("marketer-sh", "run_studio_asset").spawn(user_id, asset_id)


def _family(rows: list[dict[str, Any]]) -> dict[str, Any]:
    readings = [variants.reading_from_post_metrics(str(r["id"]), {
        k.removeprefix("post_"): v for k, v in r.items() if k.startswith("post_")
    } if r.get("post_sampled_at") else None) for r in rows]
    graded = variants.grade(readings)
    return {
        "min_exposures": variants.MIN_EXPOSURES,
        "variants": [
            {"id": rd.asset_id, "exposures": rd.exposures, "responses": rd.responses,
             "counted": variants.counted(rd), "grade": graded[rd.asset_id]}
            for rd in readings
        ],
    }


@router.get("/providers")
async def list_providers(ctx: AuthCtx = CurrentUser) -> list[dict[str, Any]]:
    return studio_adapters.catalog()


@router.post("/assets", status_code=status.HTTP_202_ACCEPTED, response_model=StudioAsset)
async def generate_asset(body: GenerateBody, ctx: AuthCtx = CurrentUser) -> StudioAsset:
    refuse_unbilled_generate()
    await refuse_if_flag_off("generate")
    try:
        row = await studio.submit(
            user_id=ctx.user_id, kind=body.kind, prompt=body.prompt, provider=body.provider,
            campaign_id=body.campaign_id, variant_of=body.variant_of,
            source_asset_id=body.source_asset_id, voice=body.voice,
        )
    except NotConfigured as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)) from None
    except studio.StudioNotFound as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e)) from None
    except studio.BudgetSpent as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from None
    except GenerationRefused as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from None
    try:
        _dispatch(ctx.user_id, str(row["id"]))
    except Exception as e:  # noqa: BLE001 - a row that cannot run is failed, not left generating
        await repo.fail(row["id"], user_id=ctx.user_id,
                        error=f"could not start the worker: {type(e).__name__}", cost_minor=0)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="could not start the generation") from None
    return _out(row)


@router.get("/assets", response_model=list[StudioAsset])
async def list_assets(
    campaign_id: UUID | None = None, limit: int = Query(default=50, ge=1, le=200),
    ctx: AuthCtx = CurrentUser,
) -> list[StudioAsset]:
    rows = await repo.list_for_user(ctx.user_id, campaign_id=campaign_id, limit=limit)
    return [_out(r) for r in rows]


@router.get("/assets/{asset_id}")
async def get_asset(asset_id: UUID, ctx: AuthCtx = CurrentUser) -> dict[str, Any]:
    row = await repo.get(asset_id, user_id=ctx.user_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    base = row["variant_of"] or row["id"]
    family = await repo.family(base, user_id=ctx.user_id)
    return {**_out(row).model_dump(mode="json"), "family": _family(family)}


@router.post("/assets/{asset_id}/grade")
async def grade_asset_variants(asset_id: UUID, ctx: AuthCtx = CurrentUser) -> dict[str, Any]:
    """Grade the asset's family and store each verdict. Only recorded numbers
    decide: a variant below the minimum sample stays undecided."""
    row = await repo.get(asset_id, user_id=ctx.user_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    base = row["variant_of"] or row["id"]
    fam = _family(await repo.family(base, user_id=ctx.user_id))
    await repo.set_verdicts(ctx.user_id, {v["id"]: v["grade"] for v in fam["variants"]})
    return {"asset_id": str(asset_id), "base_id": str(base), **fam}


@router.post("/assets/{asset_id}/post", response_model=StudioAsset)
async def link_asset_post(asset_id: UUID, body: PostBody, ctx: AuthCtx = CurrentUser) -> StudioAsset:
    try:
        row = await repo.link_post(asset_id, user_id=ctx.user_id, job_id=body.job_id)
    except repo.LinkRefused as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from None
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return _out(row)
