from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from marketer.config import settings
from marketer.logging import configure as _configure_logging
from marketer.repos import campaigns as campaigns_repo

from .cors import resolve_cors_origins
from .rate_limit import limiter
from .routes import ad_creatives, admetos, admetos_events, admin, ads, articles, billing, brand_kit, calendar, campaigns, cinema, cms, connect, design, dramas, failures, formats, gatekeeper, headshots, healthz, image_posts, jobs, kits, library, metrics, motion, niches, oauth, ops, performance, personas, providers, research, revenue, scheduled_posts, seo_audits, spend, studio, style_presets, templates, tokens, ugc, users, voices, webhook_endpoints, webhooks, x402
from .security_headers import SecurityHeadersMiddleware

logger = logging.getLogger(__name__)


def _run_boot_preflight() -> None:
    """Run the config-health preflight and log the report at boot.

    Non-fatal by default: a WARN/ERROR finding is visibility, not a
    gate — misconfiguration must never take an otherwise-working API
    down. When `settings.preflight_strict` is True, an ERROR-level
    finding raises instead, so operators who want "fail loud at deploy"
    can opt into it explicitly.
    """
    from marketer.services.preflight import run_preflight  # noqa: PLC0415

    try:
        report = run_preflight()
    except Exception:  # noqa: BLE001 — preflight itself must never break boot
        logger.error("preflight.crashed", exc_info=True)
        return

    for check in report.checks:
        message = f"preflight.{check.capability}: {check.message}"
        if check.status == "error":
            logger.error(message, extra=check.details)
        elif check.status == "warn":
            logger.warning(message, extra=check.details)
        else:
            logger.info(message)

    logger.info(
        "preflight.summary",
        extra={
            "overall_status": report.overall_status,
            "error_count": len(report.errors),
            "warn_count": len(report.warnings),
            "check_count": len(report.checks),
        },
    )

    if settings.preflight_strict and report.errors:
        names = ", ".join(c.capability for c in report.errors)
        raise RuntimeError(
            f"preflight_strict=True and config health report has ERROR(s): {names}"
        )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    _run_boot_preflight()
    # The hosted MCP endpoint's request handling runs in this task group.
    async with app.state.mcp.session_manager.run():
        yield


async def _budget_spent_handler(request, exc: Exception):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


def create_app() -> FastAPI:
    from marketer.admetos import verify_deployment_identity  # noqa: PLC0415

    verify_deployment_identity()
    _configure_logging()

    app = FastAPI(title="marketer api", version="0.1.0", lifespan=_lifespan)

    # ── Rate limiting (must be registered before CORS middleware) ─────────────
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)

    # Every spend-bearing campaign path admits through campaigns.admit; a
    # refusal reads the same everywhere (a create, a retry, a generation).
    app.add_exception_handler(campaigns_repo.BudgetSpent, _budget_spent_handler)

    allow_origins, allow_credentials = resolve_cors_origins(
        settings.web_origin, settings.app_url
    )
    if allow_origins == ["*"]:
        logger.warning(
            "MARKETER_WEB_ORIGIN and MARKETER_APP_URL unset; falling back "
            "to '*' with allow_credentials=False. Configure for production."
        )
    elif not settings.web_origin.strip() and settings.app_url.strip():
        logger.warning(
            "MARKETER_WEB_ORIGIN unset; using MARKETER_APP_URL for CORS: %s",
            allow_origins[0],
        )

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(healthz.router, prefix="", tags=["health"])
    # OAuth 2.1 authorization server. Mounted at the root because its paths
    # are fixed by spec (/oauth/*, /.well-known/*), and its errors carry the
    # spec's JSON shape rather than FastAPI's {"detail": ...}.
    app.add_exception_handler(oauth.OAuthProblem, oauth.oauth_problem_handler)
    app.include_router(oauth.router, prefix="", tags=["oauth"])
    app.include_router(users.router, prefix="/api/v1/users", tags=["users"])
    app.include_router(admetos.router, prefix="/api/v1/auth/admetos", tags=["auth"])
    app.include_router(admetos_events.router, prefix="/api/v1/admetos", tags=["auth"])
    app.include_router(niches.router, prefix="/api/v1/niches", tags=["niches"])
    app.include_router(performance.router, prefix="/api/v1/niches", tags=["performance"])
    app.include_router(jobs.router, prefix="/api/v1/jobs", tags=["jobs"])
    app.include_router(articles.router, prefix="/api/v1/articles", tags=["articles"])
    app.include_router(admin.router, prefix="/api/v1/admin", tags=["admin"])
    app.include_router(ads.router, prefix="/api/v1/ads", tags=["ads"])
    app.include_router(revenue.router, prefix="/api/v1/revenue", tags=["revenue"])
    app.include_router(calendar.router, prefix="/api/v1/calendar", tags=["calendar"])
    app.include_router(brand_kit.router, prefix="/api/v1/brand-kit", tags=["brand-kit"])
    app.include_router(webhook_endpoints.router, prefix="/api/v1/webhook-endpoints", tags=["webhooks-out"])
    app.include_router(spend.router, prefix="/api/v1/spend", tags=["spend"])
    app.include_router(connect.router, prefix="/api/v1/connect", tags=["connect"])
    app.include_router(tokens.router, prefix="/api/v1/tokens", tags=["tokens"])
    app.include_router(voices.router, prefix="/api/v1/voices", tags=["voices"])
    app.include_router(billing.router, prefix="/api/v1/billing", tags=["billing"])
    app.include_router(metrics.router, prefix="/api/v1/metrics", tags=["metrics"])
    app.include_router(webhooks.router, prefix="/api/v1/webhooks", tags=["webhooks"])
    app.include_router(x402.router, prefix="/api/v1/x402", tags=["x402"])
    app.include_router(library.router, prefix="/api/v1/library", tags=["library"])
    app.include_router(style_presets.router, prefix="/api/v1/style-presets", tags=["style-presets"])
    app.include_router(kits.router, prefix="/api/v1/kits", tags=["kits"])
    app.include_router(campaigns.router, prefix="/api/v1/campaigns", tags=["campaigns"])
    app.include_router(studio.router, prefix="/api/v1/studio", tags=["studio"])
    app.include_router(image_posts.router, prefix="/api/v1/image-posts", tags=["image-posts"])
    app.include_router(templates.router, prefix="/api/v1/templates", tags=["templates"])
    app.include_router(providers.router, prefix="/api/v1/providers", tags=["providers"])
    app.include_router(ops.router, prefix="/api/v1/ops", tags=["ops"])
    app.include_router(failures.router, prefix="/api/v1/failures", tags=["failures"])

    # ── Ported feature surfaces (each fails closed to 409 when its flag
    # or key is absent — see the feature's settings in marketer.config).
    app.include_router(ad_creatives.router, prefix="/api/v1/ad-creatives", tags=["ad-creatives"])
    app.include_router(seo_audits.router, prefix="/api/v1/seo-audits", tags=["seo-audits"])
    app.include_router(ugc.router, prefix="/api/v1/ugc", tags=["ugc"])
    app.include_router(dramas.router, prefix="/api/v1/dramas", tags=["dramas"])
    app.include_router(cinema.router, prefix="/api/v1/cinema", tags=["cinema"])
    app.include_router(design.router, prefix="/api/v1/design", tags=["design"])
    app.include_router(personas.router, prefix="/api/v1/personas", tags=["personas"])
    app.include_router(headshots.router, prefix="/api/v1/headshots", tags=["headshots"])
    app.include_router(motion.router, prefix="/api/v1/motion", tags=["motion"])
    app.include_router(formats.router, prefix="/api/v1/formats", tags=["formats"])
    app.include_router(research.router, prefix="/api/v1/research", tags=["research"])
    app.include_router(
        scheduled_posts.router, prefix="/api/v1/scheduled-posts", tags=["scheduled-posts"]
    )
    app.include_router(cms.router, prefix="/api/v1/cms", tags=["cms"])
    app.include_router(gatekeeper.router, prefix="/api/v1/gatekeeper", tags=["gatekeeper"])

    # Hosted MCP (Streamable HTTP) at /api/mcp: the stdio server's tools,
    # behind personal access tokens and Admetos access tokens.
    from . import mcp_endpoint

    mcp_endpoint.mount(app)

    # Durable ad workflows (Inngest). No-op unless ads + Inngest are configured;
    # when enabled this serves the functions at /api/inngest.
    try:
        from marketer.services import inngest_app

        inngest_app.mount(app)
    except Exception:  # noqa: BLE001 — workflow wiring must never break boot
        logger.warning("inngest mount skipped", exc_info=True)

    # ── OpenTelemetry FastAPI per-app instrumentation ──────────────────────
    # Called AFTER routes are registered so the instrumentor captures the
    # full route table (needed for http.route attribute on spans).
    # The global TracerProvider was initialised by _configure_logging() →
    # init_tracing(). When OTEL is disabled the instrumentor is a no-op.
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: PLC0415

        FastAPIInstrumentor.instrument_app(app)
    except ImportError:
        pass  # package not installed; tracing stays disabled

    from .openapi import customize_openapi

    customize_openapi(app)
    return app
