"""Inngest wiring — durable background workflows for ads, served on the same
FastAPI app and deployed via Modal.

Same discipline as the Composio adapter: config-gated and lazy. When ads are
disabled (or the ``inngest`` package isn't installed), ``mount`` is a clean
no-op and NOTHING is registered — the app runs identically. Only when enabled
do we build the client, register the durable functions, and serve them at
``/api/inngest`` for Inngest Cloud (or the dev server) to invoke.

The functions are thin: each ``ctx.step`` calls the plain, unit-tested logic in
services/ad_workflows.py. Retries/checkpoints are Inngest's job; correctness of
the work is tested independently of the runtime.
"""
from __future__ import annotations

import logging

from ..config import settings

log = logging.getLogger(__name__)

# Event names (kept as constants so producers and the functions agree).
EVENT_OPTIMIZE = "ads/campaign.optimize"
EVENT_METRICS_SYNC = "ads/metrics.sync"


def is_enabled() -> bool:
    """Inngest is active only when ads are on AND we have either a dev server
    or a signing key (Cloud)."""
    return bool(
        settings.ads_enabled
        and (settings.inngest_dev or settings.inngest_signing_key)
    )


def mount(app) -> bool:
    """Register + serve the ads workflows on ``app``. Returns True if mounted,
    False (no-op) when disabled or the package is missing. Never raises."""
    if not is_enabled():
        return False
    try:
        import inngest  # type: ignore
        import inngest.fast_api  # type: ignore
    except Exception as e:  # noqa: BLE001 — package optional
        log.warning("inngest not mounted: %s", e)
        return False

    try:
        client = inngest.Inngest(
            app_id="marketer-ads",
            is_production=not settings.inngest_dev,
            logger=log,
        )
        functions = _build_functions(inngest, client)
        inngest.fast_api.serve(app, client, functions)
        log.info("inngest mounted with %d function(s)", len(functions))
        return True
    except Exception as e:  # noqa: BLE001 — never let workflow wiring break boot
        log.warning("inngest mount failed: %s", e)
        return False


def _build_functions(inngest, client) -> list:
    """Construct the durable functions. Imported logic is the tested code in
    ad_workflows; here we only add the durable-step envelope."""
    from . import ad_workflows

    @client.create_function(
        fn_id="ads-metrics-sync",
        trigger=inngest.TriggerCron(cron="0 * * * *"),  # hourly
    )
    async def metrics_sync(ctx) -> dict:  # pragma: no cover - runtime wrapper
        async def _run():
            user_ids = ctx.event.data.get("user_ids", []) if ctx.event else []
            if not user_ids:
                user_ids = sorted({key.rsplit(":", 2)[0] for key in settings.meta_bindings})
            return await ad_workflows.sync_all_accounts_metrics(user_ids=user_ids)

        written = await ctx.step.run("sync", _run)
        return {"rows_written": written}

    @client.create_function(
        fn_id="ads-optimize",
        trigger=inngest.TriggerEvent(event=EVENT_OPTIMIZE),
    )
    async def optimize(ctx) -> dict:  # pragma: no cover - runtime wrapper
        data = ctx.event.data
        user_id = data["user_id"]
        campaign_id = data["campaign_id"]

        async def _run():
            from uuid import UUID  # noqa: PLC0415

            return await ad_workflows.optimize_campaign(
                user_id=user_id, campaign_id=UUID(str(campaign_id))
            )

        result = await ctx.step.run("optimize", _run)
        return result

    @client.create_function(
        fn_id="ads-confirm-pending",
        trigger=inngest.TriggerCron(cron="*/5 * * * *"),
    )
    async def reconcile(ctx) -> dict:
        # Separate from hourly delivery so one slow insights fetch cannot
        # prevent reconciliation. This step never repeats a provider write.
        from . import meta_receipts

        return await ctx.step.run("confirm-pending", meta_receipts.recover_pending)

    return [metrics_sync, optimize, reconcile]
