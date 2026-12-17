from __future__ import annotations

import os
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from marketer.models import Job, JobStatus, PostMetrics
from marketer.repos import jobs as jobs_repo
from marketer.repos import post_metrics as post_metrics_repo

from ..auth import AuthCtx, CurrentUser, require_person
from ..hosted_safety import refuse_if_flag_off, refuse_unbilled_generate
from ..rate_limit import limiter

router = APIRouter()


class JobEnqueue(BaseModel):
    niche_id: UUID
    platform: Literal["tiktok", "reels", "shorts"]


@router.get("", response_model=list[Job])
async def list_jobs(
    ctx: AuthCtx = CurrentUser,
    status_filter: JobStatus | None = None,
    niche_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[Job]:
    return await jobs_repo.list_for_user(
        ctx.user_id, status=status_filter, niche_id=niche_id, limit=limit
    )


@router.get("/{job_id}", response_model=Job)
async def get_job(job_id: UUID, ctx: AuthCtx = CurrentUser) -> Job:
    job = await jobs_repo.get(job_id, user_id=ctx.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return job


@router.post("", response_model=Job, status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("20/minute")
async def enqueue_job(
    request: Request, body: JobEnqueue, ctx: AuthCtx = CurrentUser
) -> Job:
    """Spawn a pipeline run on Modal. Returns the queued Job row;
    poll GET /{job_id} for status."""
    refuse_unbilled_generate()
    await refuse_if_flag_off("generate")
    import modal

    from marketer.repos import niches as niches_repo

    # Ownership/existence check up front: without it a foreign or
    # nonexistent niche_id inserts a spurious row (or 500s on the FK)
    # and only fails later, inside the Modal container.
    niche = await niches_repo.get(body.niche_id, user_id=ctx.user_id)
    if niche is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="channel not found")
    if body.platform not in niche.platforms:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{body.platform} isn't enabled for this channel",
        )

    # Prepaid-credit gate, up front. Without this a $0-balance user gets a
    # "queued" job that dies deep in the pipeline on SpendCapExceeded — the
    # audit's "first five minutes" failure. Refuse at the button instead,
    # with a message a human can act on (the client offers "Add credit").
    from marketer.services.run_estimate import refuse_if_credit_short

    await refuse_if_credit_short(ctx.user_id, niche)

    job = await jobs_repo.create(
        user_id=ctx.user_id, niche_id=body.niche_id, platform=body.platform
    )
    fn = modal.Function.from_name("marketer-sh", "run_pipeline")
    # Pass the job id so the pipeline reuses THIS row — otherwise the id
    # we just returned to the client never leaves `queued`.
    fn.spawn(ctx.user_id, str(body.niche_id), body.platform, str(job.id))
    return job


@router.get("/{job_id}/video")
async def get_job_video(job_id: UUID, ctx: AuthCtx = CurrentUser) -> FileResponse:
    """Stream the rendered mp4 for a finished job.

    Ownership is checked (the job must belong to ``ctx.user_id``). Any
    of "job missing", "no rendered video on the job", or "file missing
    on disk" produce a 404 — the web client doesn't differentiate.
    """
    job = await jobs_repo.get(job_id, user_id=ctx.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    rendered = job.rendered
    if rendered is None or not rendered.path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no rendered video")
    if not os.path.exists(rendered.path):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file missing")
    return FileResponse(rendered.path, media_type="video/mp4")


class JobMetricsResponse(BaseModel):
    latest: PostMetrics | None
    history: list[PostMetrics]


@router.get("/{job_id}/metrics", response_model=JobMetricsResponse)
async def get_job_metrics(job_id: UUID, ctx: AuthCtx = CurrentUser) -> JobMetricsResponse:
    """Return the latest analytics sample and full time-series history for a job.

    Auth-scoped: the job must belong to the requesting user. Returns 404 if the
    job does not exist or is owned by another user.  Returns ``{"latest": null,
    "history": []}`` for jobs that have never been sampled yet.
    """
    job = await jobs_repo.get(job_id, user_id=ctx.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    latest = await post_metrics_repo.latest_for_job(job_id, user_id=ctx.user_id)
    history = await post_metrics_repo.list_for_job(job_id, user_id=ctx.user_id)
    return JobMetricsResponse(latest=latest, history=history)


@router.post("/{job_id}/approve", response_model=Job, status_code=status.HTTP_202_ACCEPTED)
async def approve_job(job_id: UUID, ctx: AuthCtx = CurrentUser) -> Job:
    """Operator sign-off on an `awaiting_approval` job. Spawns the Modal
    `finish_scheduling` function, which uploads + schedules the already
    rendered video and marks the job done. The hold is the person's: an
    agent cannot release it."""
    require_person(ctx, "approves a post held for approval")
    await refuse_if_flag_off("publish")
    import modal

    # Atomic claim: exactly one approve call transitions the row out of
    # awaiting_approval, so a double-click can't spawn two schedulers
    # (and two social posts).
    job = await jobs_repo.claim_for_scheduling(job_id, user_id=ctx.user_id)
    if job is None:
        existing = await jobs_repo.get(job_id, user_id=ctx.user_id)
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"job is {existing.status.value}, not awaiting_approval",
        )
    fn = modal.Function.from_name("marketer-sh", "finish_scheduling")
    fn.spawn(ctx.user_id, str(job_id))
    return job


@router.post("/{job_id}/reject", response_model=Job)
async def reject_job(job_id: UUID, ctx: AuthCtx = CurrentUser) -> Job:
    """Operator veto on an `awaiting_approval` job. The rendered video
    stays on the volume (retention GC handles cleanup); the job is marked
    failed so it never posts."""
    job = await jobs_repo.claim_for_rejection(job_id, user_id=ctx.user_id)
    if job is None:
        # Not owned/absent, or no longer awaiting_approval (e.g. a concurrent
        # approve already claimed it) — atomic, so reject can't clobber a job
        # that has already advanced toward posting.
        existing = await jobs_repo.get(job_id, user_id=ctx.user_id)
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"job is {existing.status.value}, not awaiting_approval",
        )
    return job


@router.post("/{job_id}/retry", response_model=Job, status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("20/minute")
async def retry_job(
    request: Request, job_id: UUID, ctx: AuthCtx = CurrentUser
) -> Job:
    """Re-run a previously failed job from scratch. Only works on jobs in
    `failed` state owned by the caller."""
    refuse_unbilled_generate()
    await refuse_if_flag_off("generate")
    import modal

    from marketer.config import settings as marketer_settings

    # Credit-gate BEFORE the atomic reset so a refused retry leaves the job
    # untouched in `failed` (resetting first would strand it in `queued`).
    # Only fetched when billing is on — self-hosted deploys skip the reads.
    if marketer_settings.billing_enabled:
        from marketer.repos import niches as niches_repo
        from marketer.services.run_estimate import refuse_if_credit_short

        existing = await jobs_repo.get(job_id, user_id=ctx.user_id)
        # Gate only jobs that are actually retryable — a retry of a
        # done/queued job must keep returning 409 (below), not 402, or the
        # client would offer "Add credit" for a job no balance can retry.
        if existing is not None and existing.status == JobStatus.failed:
            niche = await niches_repo.get(existing.niche_id, user_id=ctx.user_id)
            if niche is not None:
                await refuse_if_credit_short(ctx.user_id, niche)

    job = await jobs_repo.reset_for_retry(job_id, user_id=ctx.user_id)
    if job is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="job not found, not owned, or not in failed state",
        )
    fn = modal.Function.from_name("marketer-sh", "run_pipeline")
    # Reuse the job's own row: the retried id is the id that progresses.
    fn.spawn(ctx.user_id, str(job.niche_id), job.platform, str(job.id))
    return job


class JobReceipt(BaseModel):
    """What one video actually cost: the metered provider spend and the
    amount charged to the prepaid balance (margin included)."""

    metered_usd: str
    charged_usd: str | None  # None when billing is disabled (self-hosted)
    billing_enabled: bool


@router.get("/{job_id}/receipt", response_model=JobReceipt)
async def get_job_receipt(job_id: UUID, ctx: AuthCtx = CurrentUser) -> JobReceipt:
    """The per-video receipt: estimate lives on the client; this is what
    the run actually consumed once real calls were metered."""
    from marketer.config import settings as marketer_settings
    from marketer.repos import spend as spend_repo

    job = await jobs_repo.get(job_id, user_id=ctx.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    costs = await spend_repo.cost_by_job([job_id], user_id=ctx.user_id)
    metered = costs.get(job_id) or Decimal("0")

    charged: Decimal | None = None
    if marketer_settings.billing_enabled:
        from marketer.repos import billing as billing_repo

        charged = await billing_repo.charged_for_job(ctx.user_id, job_id)

    return JobReceipt(
        metered_usd=str(metered.quantize(Decimal("0.0001"))),
        charged_usd=str(charged.quantize(Decimal("0.0001"))) if charged is not None else None,
        billing_enabled=marketer_settings.billing_enabled,
    )
