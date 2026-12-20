"""Modal app entrypoint.

Hosts two surfaces in one app:
- `run_pipeline(user_id, niche_id, platform)` — one Job, end-to-end.
- `nightly_batch()` — cron that enqueues one Job per active niche.
- `api` — FastAPI ASGI app for the web UI to call.

Local dev:
    modal run modal_app.py::run_pipeline \\
        --user-id user_123 --niche-id <uuid> --platform tiktok
Deploy:
    modal deploy modal_app.py
"""
from __future__ import annotations

import modal

# Initialise JSON logging + Sentry at import time so any error during
# Modal container startup is captured before user code runs.
from marketer.logging import configure as _configure_logging

# Import settings before any @app.function decorator so that
# pipeline_global_concurrency is resolved at deploy time.
from marketer.config import settings as _settings

_configure_logging()

APP_NAME = "marketer-sh"

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg")
    .pip_install_from_pyproject("pyproject.toml")
    .add_local_python_source("marketer", "backend", "scripts")
)

artifacts = modal.Volume.from_name("marketer-artifacts", create_if_missing=True)
assets = modal.Volume.from_name("marketer-assets", create_if_missing=True)

# Named Modal secrets mounted into every function. A missing name fails
# deploy (same contract as marketer-ayrshare): create the extra/providers
# secrets even if every value is empty, so later keys actually reach
# production instead of silently failing closed.
#
# marketer-extra:     WEB_ORIGIN, APP_URL, billing/Stripe, Resend, Sentry,
#                     Clerk audience, bootstrap admin, hosted-safety flags
# marketer-providers: fal, ElevenLabs, OpenRouter, Exa, Wasabi, Composio,
#                     Inngest, Context.dev, MuAPI, Pexels, Pixabay
CORE_SECRET_NAMES = (
    "marketer-openai",
    "marketer-xai",
    "marketer-ayrshare",
    "marketer-database",
    "marketer-clerk",
)
EXTRA_SECRET_NAMES = (
    "marketer-extra",
    "marketer-providers",
)
SECRET_NAMES = (*CORE_SECRET_NAMES, *EXTRA_SECRET_NAMES)

secrets = [modal.Secret.from_name(name) for name in SECRET_NAMES]

app = modal.App(APP_NAME, image=image, secrets=secrets)


async def _job_attempt_at(job_id: str):
    """Fetch a job row's own `updated_at`, fresh, for idempotency keying.

    Deliberately a raw read here rather than a repos/jobs.py addition —
    jobs.py is owned by another team this cycle. See
    marketer.services.idempotency's module docstring for why keying off
    the row's own updated_at (rather than job_id alone) is what lets a
    legitimate retry get a fresh key while two spawns racing the *same*
    attempt collide on the same one.
    """
    from uuid import UUID

    from marketer.db import get_pool

    pool = await get_pool()
    row = await pool.fetchrow(
        "select updated_at from jobs where id = $1", UUID(str(job_id))
    )
    return row["updated_at"] if row else None


def _unbilled_skip() -> dict | None:
    """HTTP 402 is the edge. Workers must still refuse if invoked via
    ``modal run``, a leftover queue row, or a cron that missed the gate."""
    from marketer.billing.gates import unbilled_generate_blocked

    if unbilled_generate_blocked():
        return {"status": "skipped_unbilled"}
    return None


async def _generate_flag_off() -> bool:
    """Admin generate kill-switch. HTTP enqueue and campaign_tick already
    honor this; posting-window cron and leftover niche-window invokes
    must too, or a disabled flag still buys a full video per due slot."""
    from marketer.repos import feature_flags as flags_repo

    return not await flags_repo.allowed("generate")


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 60,
    max_containers=_settings.pipeline_global_concurrency,
)
async def run_pipeline(
    user_id: str, niche_id: str, platform: str, job_id: str | None = None
) -> dict:
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.pipeline import run_job
    from marketer.services import idempotency
    from marketer.services.otel import force_flush

    # Idempotency guard: only meaningful when resuming an existing job row
    # (retry_job / enqueue_job / campaign_runner all pass job_id). Closes
    # the window where jobs_repo.reset_for_retry's non-atomic
    # read-then-write lets a double-click on Retry spawn run_pipeline
    # twice for the same attempt — see services/idempotency.py's
    # docstring for the key scheme. A fresh CLI invocation with no job_id
    # has no existing row to duplicate, so it's exempt.
    guard_key: str | None = None
    if job_id:
        attempt_at = await _job_attempt_at(job_id)
        if attempt_at is not None:
            guard_key = idempotency.pipeline_key(job_id, attempt_at)
            if not await idempotency.claim_spawn(guard_key):
                return {"status": "skipped_duplicate", "job_id": job_id}

    try:
        job = await run_job(
            user_id=user_id,
            niche_id=UUID(niche_id),
            platform=platform,
            job_id=UUID(job_id) if job_id else None,
        )
        artifacts.commit()
        if guard_key:
            await idempotency.mark_done(guard_key, result={"status": job.status.value})
        return job.model_dump(mode="json")
    finally:
        # Flush the OTEL BatchSpanProcessor so the spans for this pipeline run
        # are exported before the Modal container is reclaimed. Without this,
        # the last ~5 s of buffered spans may be lost on container exit.
        force_flush(timeout_ms=5000)


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 10,
)
async def finish_scheduling(user_id: str, job_id: str) -> dict:
    """Resume an operator-approved job at the scheduling stage.

    Spawned by `POST /api/v1/jobs/{id}/approve` — the video is already
    rendered on the artifacts volume; only the Ayrshare upload +
    schedule remain."""
    from uuid import UUID
    from marketer.pipeline import schedule_approved_job
    from marketer.services.otel import force_flush

    try:
        job = await schedule_approved_job(user_id=user_id, job_id=UUID(job_id))
        return job.model_dump(mode="json")
    finally:
        force_flush(timeout_ms=5000)


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 15,
)
async def render_composition(user_id: str, composition_id: str) -> dict:
    """Render a library composition (remix of existing clips) to a new
    video. Spawned by `POST /api/v1/library/compositions`."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.services.compose import render_composition as _render

    comp = await _render(user_id=user_id, composition_id=UUID(composition_id))
    artifacts.commit()
    return comp.model_dump(mode="json")


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 30,
)
async def run_image_post(user_id: str, image_post_id: str) -> dict:
    """Drive one image post (still or carousel) to a terminal state."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.services.image_posts import run_image_post as _run

    result = await _run(user_id=user_id, image_post_id=UUID(image_post_id))
    artifacts.commit()
    return {"status": result.get("status")}


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 15,
)
async def run_studio_asset(user_id: str, asset_id: str) -> dict:
    """Generate one Studio asset (image, video, voice or copy) to ready or failed."""
    from uuid import UUID
    from marketer.repos import studio_assets
    from marketer.studio.service import run as _run

    skip = _unbilled_skip()
    if skip:
        await studio_assets.fail(UUID(asset_id), user_id=user_id,
                                 error="unbilled usage is disabled", cost_minor=0)
        return skip

    row = await _run(user_id=user_id, asset_id=UUID(asset_id))
    artifacts.commit()
    return {"status": row["status"] if row else "skipped"}


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 10,
)
async def finish_image_post(user_id: str, image_post_id: str) -> dict:
    """Resume an approved image post at the scheduling stage."""
    from uuid import UUID
    from marketer.services.image_posts import schedule_image_post as _schedule

    result = await _schedule(user_id=user_id, image_post_id=UUID(image_post_id))
    return {"status": result.get("status")}


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 15,
)
async def run_template_remix(
    user_id: str, template_id: str, product_path: str, count: int, note: str
) -> dict:
    """Generate template-aesthetic remixes with the user's product."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.services.template_remix import run_remix

    result = await run_remix(
        user_id=user_id, template_id=UUID(template_id),
        product_path=product_path, count=count, note=note,
    )
    artifacts.commit()
    return result


@app.function(
    volumes={"/assets": assets},
    timeout=60 * 5,
)
async def prewarm_voice_previews() -> dict:
    """Synthesize any missing voice-preview samples so the onboarding
    play button is instant. Run once after deploy:

        modal run modal_app.py::prewarm_voice_previews
    """
    skip = _unbilled_skip()
    if skip:
        return skip
    from backend.routes.voices import ALLOWED_VOICES, PREVIEW_LINE, preview_path
    from marketer.services import openai_tts

    created: list[str] = []
    for voice in sorted(ALLOWED_VOICES):
        path = preview_path(voice)
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        await openai_tts.synthesize(PREVIEW_LINE, path, voice=voice)
        created.append(voice)
    assets.commit()
    return {"created": created, "skipped": len(ALLOWED_VOICES) - len(created)}


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 60 * 3,  # sequential platforms: up to 3 renders back-to-back
)
async def run_niche_window(
    user_id: str, niche_id: str, platforms: list[str], window_bucket: str | None = None
) -> list[dict]:
    """Run one niche's posting window: every configured platform,
    sequentially, inside a single container.

    Sequential matters: the per-niche advisory lock means concurrent
    per-platform spawns would race it and mark all but one `skipped` —
    a multi-platform niche would silently post to a single platform
    every window, forever. That advisory lock (inside run_job) is what
    protects against a *concurrent* duplicate spawn actually double-
    rendering; `window_bucket` (set by `nightly_batch`, the 30-min slot
    it decided was due) is a second, cheaper guard against the cron
    itself firing twice for the same slot before the first spawn's job
    row is visible to `has_active_for_niche` — belt and suspenders, not
    a replacement for the advisory lock.
    """
    from uuid import UUID
    from marketer.billing.gates import unbilled_generate_blocked
    from marketer.pipeline import run_job
    from marketer.services import idempotency
    from marketer.services.otel import force_flush

    if unbilled_generate_blocked():
        return [{"status": "skipped_unbilled", "niche_id": niche_id}]
    if await _generate_flag_off():
        return [{"status": "skipped_generate_disabled", "niche_id": niche_id}]

    if window_bucket:
        guard_key = idempotency.niche_window_key(niche_id, window_bucket)
        if not await idempotency.claim_spawn(guard_key):
            return [{"status": "skipped_duplicate", "niche_id": niche_id, "window_bucket": window_bucket}]

    results: list[dict] = []
    try:
        for platform in platforms:
            job = await run_job(
                user_id=user_id, niche_id=UUID(niche_id), platform=platform
            )
            results.append(job.model_dump(mode="json"))
        artifacts.commit()
        if window_bucket:
            await idempotency.mark_done(guard_key)
        return results
    finally:
        force_flush(timeout_ms=5000)


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    schedule=modal.Cron("*/30 * * * *"),  # poll every 30 min; per-niche windows decide
    timeout=60 * 10,
)
async def nightly_batch() -> dict:
    """Walk every user's active niches and spawn one window-run per niche
    whose next posting window falls within the next ~30 min.

    Spawns (fire-and-forget) rather than awaiting: the cron container
    should not sit blocked for the length of the slowest render, and one
    failed pipeline must not poison the batch. An idempotency guard skips
    niches that already have a live job, so an overlapping or delayed
    cron tick can't double-enqueue the same window.
    """
    from datetime import datetime, timedelta, timezone
    from marketer.billing.gates import unbilled_generate_blocked
    from marketer.db import get_pool
    from marketer.repos import jobs as jobs_repo
    from marketer.repos import niches as niches_repo
    from marketer.services import idempotency

    if unbilled_generate_blocked():
        return {"spawned": 0, "skipped_active": 0, "skipped_unbilled": True}
    # Same contract as campaign_tick: skip before walking users so a
    # disabled generate flag cannot still buy a video for every due window.
    if await _generate_flag_off():
        return {"spawned": 0, "skipped_active": 0, "skipped_generate_disabled": True}

    pool = await get_pool()
    rows = await pool.fetch("select id from users")
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(minutes=30)
    # Bucketed once per tick (not per-niche) so every niche spawned by
    # this invocation shares the identity of "this cron slot" — see
    # run_niche_window's window_bucket param / services/idempotency.py.
    window_bucket = idempotency.floor_bucket(now, minutes=30)

    spawned = 0
    skipped = 0
    for r in rows:
        user_id = r["id"]
        for niche in await niches_repo.list_for_user(user_id):
            # Scan a week of forward windows so we don't silently miss
            # a slot whose tz puts today's instance in the past (or
            # tomorrow's instance closer than today's). The horizon is
            # still 30 min, but we evaluate each window across 0..7 days
            # and let the comparison decide.
            due = any(
                now <= w.at(now + timedelta(days=offset)).astimezone(timezone.utc) < horizon
                for offset in range(0, 8)
                for w in niche.posting_windows
            )
            if not due:
                continue
            if await jobs_repo.has_active_for_niche(niche.id, within_minutes=45):
                skipped += 1
                continue
            run_niche_window.spawn(
                user_id, str(niche.id), list(niche.platforms), window_bucket
            )
            spawned += 1
    return {"spawned": spawned, "skipped_active": skipped}


@app.function(
    schedule=modal.Cron("45 * * * *"),  # hourly, offset from other crons
    timeout=60 * 10,
)
async def campaign_tick() -> dict:
    """Advance every running campaign: enforce window/budget, spawn due
    video/article work per lane cadence (campaign-attributed).

    Idempotency-guarded per hour: `tick_all()` has no per-campaign
    locking of its own (owned by another team this cycle), so if the
    hourly cron ever fires twice for the same slot — an overlapping
    schedule, a platform-level retry of this invocation — a second full
    pass would re-evaluate cadence against not-yet-visible inserts from
    the first pass and could double-spawn a lane. One key per hour-slot
    is enough granularity: this entrypoint's unit of work *is* "the
    hourly pass over every campaign."
    """
    from datetime import datetime, timezone
    from marketer.billing.gates import unbilled_generate_blocked
    from marketer.services import idempotency
    from marketer.services.campaign_runner import tick_all

    # Skip before claiming the hour slot so an unbilled deploy does not
    # consume the tick and block a later billed pass in the same hour.
    if unbilled_generate_blocked():
        return {"campaigns": 0, "errors": 0, "results": [], "skipped_unbilled": True}

    bucket = idempotency.floor_bucket(datetime.now(timezone.utc), minutes=60)
    guard_key = idempotency.campaign_tick_key(bucket)
    if not await idempotency.claim_spawn(guard_key):
        return {"campaigns": 0, "errors": 0, "results": [], "skipped_duplicate": True}

    result = await tick_all()
    await idempotency.mark_done(guard_key)
    return result


@app.function(
    schedule=modal.Cron("15 * * * *"),  # hourly, offset from other crons
    timeout=60 * 5,
)
async def reap_stale_jobs() -> dict:
    """Fail jobs/articles stuck in a non-terminal status with no progress
    for 2h+ (crashed or timed-out containers strand them there,
    unretryable)."""
    import logging
    from marketer.repos import articles as articles_repo
    from marketer.repos import idempotency as idempotency_repo
    from marketer.repos import jobs as jobs_repo

    from marketer.repos import image_posts as image_posts_repo
    from marketer.repos import gatekeeper as gatekeeper_repo
    from marketer.repos import motion_projects as motion_repo
    from marketer.repos import scheduled_posts as scheduled_posts_repo

    reaped = await jobs_repo.reap_stale(older_than_minutes=120)
    reaped_articles = await articles_repo.reap_stale(older_than_minutes=120)
    reaped_images = await image_posts_repo.reap_stale(older_than_minutes=120)
    # A crashed dispatcher strands posts in `dispatching`, where nothing
    # retries them and the user just never sees the post go out — shorter
    # window than the render reapers because a scheduled post is late the
    # moment it misses its slot.
    reaped_scheduled = await scheduled_posts_repo.reap_stale(older_than_minutes=60)
    reaped_motion = await motion_repo.reap_stale(older_than_minutes=120)
    # An intent claimed for apply whose container died looks successful
    # forever unless it is failed loudly.
    reaped_intents = await gatekeeper_repo.reap_stale(older_than_minutes=60)
    expired_intents = await gatekeeper_repo.expire_stale_pending(older_than_hours=168)
    # Idempotency claims expire on their own TTL (claim() treats an expired
    # row as reclaimable), so this is pure disk cleanup, not a correctness
    # dependency — safe to run on the same cadence as the other reapers.
    reaped_idempotency_keys = await idempotency_repo.reap_expired()
    if reaped or reaped_articles or reaped_images:
        logging.getLogger(__name__).error(
            "reaped %d stale job(s), %d article(s), %d image post(s) — a container died or timed out mid-run",
            reaped, reaped_articles, reaped_images,
        )
    return {
        "reaped": reaped,
        "reaped_articles": reaped_articles,
        "reaped_images": reaped_images,
        "reaped_idempotency_keys": reaped_idempotency_keys,
        "reaped_scheduled_posts": reaped_scheduled,
        "reaped_motion_projects": reaped_motion,
        "reaped_gatekeeper_intents": reaped_intents,
        "expired_gatekeeper_intents": expired_intents,
    }


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 30,
)
async def run_article_pipeline(
    user_id: str, niche_id: str, article_id: str | None = None, topic: str = ""
) -> dict:
    """One article, end-to-end: research → outline → write → QA →
    metadata/JSON-LD → hero image. The written-content half of the
    platform; spend is metered into the same ledger/caps as video."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.articles.pipeline import run_article
    from marketer.services.otel import force_flush

    try:
        article = await run_article(
            user_id=user_id,
            niche_id=UUID(niche_id),
            article_id=UUID(article_id) if article_id else None,
            topic=topic,
        )
        artifacts.commit()
        return article.model_dump(mode="json")
    finally:
        force_flush(timeout_ms=5000)


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 30,
)
async def run_ad_creative_run(user_id: str, run_id: str) -> dict:
    """One Ad Run: brand research → planning → every slot rendered.
    Slot fan-out is bounded inside execute_run; a failed slot fails
    alone and is individually retryable."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.adcreative.renderer import execute_run

    result = await execute_run(user_id=user_id, run_id=UUID(run_id))
    artifacts.commit()
    return result


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 10,
)
async def retry_ad_creative_slot(user_id: str, run_id: str, slot_id: str) -> dict:
    """Re-render one failed Ad Slot without re-planning the run."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.adcreative.renderer import retry_slot

    result = await retry_slot(
        user_id=user_id, run_id=UUID(run_id), slot_id=UUID(slot_id)
    )
    artifacts.commit()
    return result


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 30,
)
async def run_headshot_batch(user_id: str, batch_id: str) -> dict:
    """One headshot batch: claim, render every variant from the user's own
    source photos, settle done/partial/failed. Variant fan-out is bounded
    inside the pipeline; a failed variant fails alone and the batch is
    retryable from the gaps."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.headshots.pipeline import run_headshot_batch as _run

    result = await _run(user_id=user_id, batch_id=UUID(batch_id))
    artifacts.commit()
    return result


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60 * 60,
)
async def run_drama_pipeline(user_id: str, drama_id: str) -> dict:
    """One micro-drama end-to-end: screenplay → locked cast → per-shot
    keyframes/clips → stitch. Resumable: a retry keeps the already-paid
    screenplay, character references, and completed shots."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.drama.pipeline import run_drama

    drama = await run_drama(user_id=user_id, drama_id=UUID(drama_id))
    artifacts.commit()
    return {"status": str(getattr(drama, "status", ""))}


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 30,
)
async def run_motion_project(user_id: str, project_id: str) -> dict:
    """One motion project end-to-end: narration -> beats -> b-roll +
    kinetic type -> composited mp4. Resumable: keyframes already on the
    volume are reused instead of re-bought."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.motion.pipeline import run_motion_project as _run

    result = await _run(user_id=user_id, project_id=UUID(project_id))
    artifacts.commit()
    return result


@app.function(
    schedule=modal.Cron("*/4 * * * *"),
    timeout=60 * 10,
)
async def apply_gatekeeper_intents() -> dict:
    """Apply intents a human approved.

    Runs off-request on purpose: a bulk approval of twenty campaign
    changes must not depend on a browser tab staying open. Every apply
    re-claims atomically, so overlapping runs cannot double-spend."""
    from marketer.gatekeeper.production import DbAuditSink
    from marketer.gatekeeper.reconcile import run_apply_queue
    from marketer.gatekeeper.registry import resolve_capability

    sink = DbAuditSink()

    async def audit(**fields):
        from marketer.gatekeeper.capability import GatekeeperContext

        await sink.write(
            capability=fields["capability"],
            verdict=fields["verdict"],
            summary=fields.get("summary", ""),
            reason=fields.get("reason", ""),
            ctx=GatekeeperContext(user_id=fields["user_id"], actor="system"),
            intent_id=str(fields["intent_id"]) if fields.get("intent_id") else None,
        )

    return await run_apply_queue(resolve_capability, audit=audit)


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 10,
)
async def run_trend_research(user_id: str, report_id: str) -> dict:
    """One trend-research run for a niche: up to three Exa searches plus
    one metered LLM call, stored on the report row. Degrades to model
    knowledge (grounded=false) when Exa is unconfigured."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.research.trends import run_trend_research as _run

    return await _run(user_id=user_id, report_id=UUID(report_id))


@app.function(
    schedule=modal.Cron("* * * * *"),  # minute resolution: a due post is late by <60s
    timeout=60 * 10,
)
async def dispatch_scheduled_posts() -> dict:
    """Publish every scheduled post that has come due.

    Safe to run concurrently with itself and safe to retry: `claim_due` is
    an atomic scheduled -> dispatching UPDATE, `claim_variant` is the same
    trick per platform, and services/idempotency.py is the durable third
    guard. See src/marketer/scheduling/dispatch.py."""
    from marketer.repos.article_revisions import publish_due
    from marketer.scheduling.dispatch import run_due_dispatch

    result = await run_due_dispatch()
    # Scheduled article publication rides the same minute tick: both are
    # "something the user set a time for has come due", and giving them one
    # clock keeps a post and the article it links to from going live in
    # different minutes.
    result["published_articles"] = await publish_due()
    # Marketer's events for Admetos ride the same tick, after the work that
    # queues them, so an article published this minute is sent this minute.
    # A no-op while the bus is not configured; never raises.
    from marketer import admetos_outbox

    result["admetos_outbox"] = await admetos_outbox.safe_drain()
    return result


@app.function(timeout=60 * 10)
async def publish_scheduled_post(user_id: str, post_id: str) -> dict:
    """Publish-now path. The ROUTE already made the atomic claim before
    spawning this, so do not re-claim — just fan the claimed post out."""
    from uuid import UUID

    from marketer.scheduling.dispatch import dispatch_claimed_post

    return await dispatch_claimed_post(user_id=user_id, post_id=UUID(post_id))


@app.function(
    volumes={"/artifacts": artifacts},
    timeout=60 * 30,
)
async def run_design_project(
    user_id: str, project_id: str, from_step_id: str = ""
) -> dict:
    """Drive one design project: plan (one metered call) then execute the
    validated step graph. `from_step_id` re-runs a step + downstream."""
    skip = _unbilled_skip()
    if skip:
        return skip
    from uuid import UUID
    from marketer.design.executor import run_design_project as _run

    result = await _run(
        user_id=user_id, project_id=UUID(project_id), from_step_id=from_step_id
    )
    artifacts.commit()
    return result


@app.function(
    volumes={"/artifacts": artifacts},
    schedule=modal.Cron("0 9 * * *"),  # 09:00 UTC daily
    timeout=60 * 30,
)
def gc_artifacts() -> dict:
    """Daily GC: delete job artifact dirs older than 30 days,
    plus aged Wasabi / media_assets rows. Job/spend ledger rows stay."""
    import asyncio

    from marketer.storage.retention import gc_artifacts as _gc
    from marketer.storage.retention import gc_media_library

    result = _gc(max_age_days=30)
    library = asyncio.run(gc_media_library(max_age_days=30))
    artifacts.commit()
    return {
        "scanned": result.scanned,
        "removed": result.removed,
        "bytes_freed": result.bytes_freed,
        "library_scanned": library.scanned,
        "library_removed": library.removed,
        "library_bytes_freed": library.bytes_freed,
    }


@app.function(
    schedule=modal.Cron("30 10 * * *"),  # daily, between the 09:00 and 11:00 jobs
    timeout=60 * 10,
)
def ensure_admetos_subscriptions() -> dict:
    """Keep the Admetos event bus delivering Scalar deal events for every
    org mapped to one Marketer account (marketer.admetos_bus). Idempotent;
    a no-op while the bus is not configured."""
    import asyncio

    from marketer import admetos_bus

    if admetos_bus.bus_config() is None:
        return {"configured": False}
    return {"configured": True, "orgs": asyncio.run(admetos_bus.ensure_all())}


@app.function(
    volumes={"/artifacts": artifacts, "/assets": assets},
    timeout=60,
    min_containers=1,
)
@modal.asgi_app()
def api():
    from backend.main import create_app
    return create_app()


@app.function(
    timeout=120,
)
def apply_migrations() -> dict:
    """Apply all pending database migrations via yoyo-migrations.

    This function is idempotent: yoyo records applied migrations in the
    ``_yoyo_migration`` table and skips them on subsequent runs.

    Deploy flow
    -----------
    Run this *before* ``modal deploy`` so the schema is updated before new
    application code goes live::

        modal run modal_app.py::apply_migrations
        modal deploy modal_app.py
    """
    from scripts.migrate import status as migration_status  # noqa: PLC0415
    from scripts.migrate import up as migration_up  # noqa: PLC0415

    migration_up()
    return migration_status()


@app.function(
    schedule=modal.Cron("0 11 * * *"),  # 11:00 UTC daily — off-peak relative to 09:00 gc_artifacts
    timeout=60 * 30,
)
async def daily_analytics_sync() -> dict:
    """Pull per-post engagement metrics from Ayrshare for every job in the
    last 14 days that has a provider_post_id.

    Each invocation writes a new post_metrics row — callers can chart the
    time series. One failed fetch never kills the whole sync loop.
    """
    import asyncio
    import logging
    from datetime import datetime, timezone
    from uuid import uuid4

    from marketer.db import get_pool
    from marketer.models import PostMetrics
    from marketer.repos import post_metrics as post_metrics_repo
    from marketer.services.ayrshare_analytics import (
        AyrshareAnalyticsError,
        fetch_post_analytics,
    )

    logger = logging.getLogger(__name__)

    pool = await get_pool()
    rows = await pool.fetch(
        """
        select id, user_id, platform, payload->>'provider_post_id' as provider_post_id
          from jobs
         where created_at >= now() - interval '14 days'
           and status in ('done', 'failed')
           and payload->>'provider_post_id' is not null
        """,
    )

    now = datetime.now(timezone.utc)
    ok = 0
    errors = 0

    async def _sync_one(job_id, user_id: str, platform: str, provider_post_id: str) -> None:
        nonlocal ok, errors
        try:
            raw = await fetch_post_analytics(provider_post_id, platforms=[platform])
            # Ayrshare nests analytics per-platform under a top-level
            # "analytics" key.  We try to unpack the relevant sub-dict for
            # the canonical columns; the full raw response is always stored.
            analytics: dict = {}
            if isinstance(raw.get("analytics"), dict):
                # Ayrshare uses the internal platform name as the key
                # (tiktok / instagram / youtube).  Our platform field uses
                # our internal names; try both to be safe.
                from marketer.services.scheduler import PLATFORM_MAP
                ayr_key = PLATFORM_MAP.get(platform, platform)
                analytics = (
                    raw["analytics"].get(ayr_key)
                    or raw["analytics"].get(platform)
                    or {}
                )

            def _int(key: str) -> int | None:
                v = analytics.get(key)
                return int(v) if v is not None else None

            def _dec(key: str):
                from decimal import Decimal
                v = analytics.get(key)
                return Decimal(str(v)) if v is not None else None

            metrics = PostMetrics(
                id=uuid4(),
                user_id=user_id,
                job_id=job_id,
                provider_post_id=provider_post_id,
                platform=platform,
                sampled_at=now,
                views=_int("views") if _int("views") is not None else _int("videoViews"),
                likes=_int("likes"),
                comments=_int("comments"),
                shares=_int("shares"),
                saves=_int("saves") if _int("saves") is not None else _int("saved"),
                watch_time_sec=_dec("totalWatchTime"),
                avg_watch_time_sec=_dec("averageWatchTime"),
                completion_rate=_dec("completionRate"),
                reach=_int("reach"),
                impressions=_int("impressions"),
                raw=raw,
                created_at=now,
            )
            await post_metrics_repo.record(metrics)
            ok += 1
        except AyrshareAnalyticsError as exc:
            logger.warning(
                "analytics fetch failed for job %s provider_post_id=%s: %s",
                job_id, provider_post_id, exc,
            )
            errors += 1
        except Exception:
            logger.exception(
                "unexpected error syncing metrics for job %s provider_post_id=%s",
                job_id, provider_post_id,
            )
            errors += 1

    # Bound the fan-out so a large backlog doesn't hammer Ayrshare's
    # rate limits and turn the whole sync into 429 noise.
    sem = asyncio.Semaphore(5)

    async def _bounded(r) -> None:
        async with sem:
            await _sync_one(r["id"], r["user_id"], r["platform"], r["provider_post_id"])

    await asyncio.gather(*[_bounded(r) for r in rows])

    if errors and not ok:
        # Total failure must be loud (ERROR crosses the Sentry threshold);
        # a warning here means a 100%-failing sync is invisible for weeks.
        logger.error("daily_analytics_sync failed entirely: errors=%d", errors)
    else:
        logger.info("daily_analytics_sync complete: ok=%d errors=%d", ok, errors)
    return {"synced": ok, "errors": errors, "total": len(rows)}


@app.local_entrypoint()
def main(user_id: str, niche_id: str, platform: str = "tiktok"):
    print(run_pipeline.remote(user_id, niche_id, platform))
