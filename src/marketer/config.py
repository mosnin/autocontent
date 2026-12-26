from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MARKETER_", env_file=".env", extra="ignore")

    openai_api_key: str = ""
    xai_api_key: str = ""
    ayrshare_api_key: str = ""
    pixabay_api_key: str = ""

    # Postgres. Any provider — the app uses plain asyncpg and no vendor SDK.
    # Use the POOLED endpoint here: Modal starts a container per invocation
    # and a direct endpoint runs out of connections quickly.
    database_url: str = ""
    # Optional unpooled endpoint, used only for migrations. Poolers run
    # PgBouncer in transaction mode, where a multi-statement DDL migration
    # can land on different backends mid-run. Neon and Supabase both expose
    # a direct host for this. Empty falls back to database_url.
    database_direct_url: str = ""
    # asyncpg prepares statements and caches them by name. PgBouncer in
    # transaction mode hands the next query to a different backend, which
    # has never seen that name — the symptom is
    # `prepared statement "__asyncpg_stmt_N__" already exists` under load.
    # 0 disables the cache, which is what a pooled endpoint requires.
    # Raise it only when pointing at a direct, unpooled endpoint.
    db_statement_cache_size: int = 0

    # Clerk JWT verification.
    clerk_jwks_url: str = ""
    clerk_issuer: str = ""
    # When set, JWT `aud` is verified against this value. Set it in
    # production so tokens minted for another frontend on the same Clerk
    # instance are rejected.
    clerk_audience: str = ""

    # Sign in with Admetos (OIDC). On only when all three are set, and then
    # it is the ONLY human sign-in: Clerk JWTs are refused (PATs still work).
    # Unprefixed on purpose: the web app reads the same three variables.
    # Managed releases explicitly refuse an incomplete identity configuration.
    admetos_required: bool = Field(False, validation_alias="ADMETOS_REQUIRED")
    admetos_issuer: str = Field("", validation_alias="ADMETOS_ISSUER")
    admetos_client_id: str = Field("", validation_alias="ADMETOS_CLIENT_ID")
    admetos_client_secret: str = Field("", validation_alias="ADMETOS_CLIENT_SECRET")
    # The Admetos event bus (consuming Scalar's deal events for Revenue).
    # On only when the three above, ADMETOS_EVENTS_URL and
    # ADMETOS_WEBHOOK_SECRET_KEY (32 bytes, base64; seals the signing secret
    # the bus returns once per subscription) are all set. Off = the Scalar
    # revenue source answers 503 and nothing subscribes.
    admetos_events_url: str = Field("", validation_alias="ADMETOS_EVENTS_URL")
    # Admetos research (ADR 0033): web research with sources and the tool
    # catalog, paid from the org's Admetos wallet. Off when unset.
    admetos_research_url: str = Field("", validation_alias="RESEARCH_URL")
    # Admetos connections (ADR 0035): Google Ads and Meta Ads connected once
    # in Admetos Accounts and granted to Marketer there. With it, ads connect
    # and run through Admetos for accounts linked to an org. Off when unset.
    admetos_connections_url: str = Field("", validation_alias="ADMETOS_CONNECTIONS_URL")
    admetos_webhook_secret_key: str = Field("", validation_alias="ADMETOS_WEBHOOK_SECRET_KEY")
    # Where the bus delivers. Empty = <app_url>/api/v1/revenue/sources/scalar/events.
    admetos_events_webhook_url: str = Field("", validation_alias="ADMETOS_EVENTS_WEBHOOK_URL")

    aspect: str = "9:16"

    # Model used by every Agents-SDK stage (ideation, scriptwriter,
    # visual director, QA, niche draft). Pinned explicitly so LLM spend
    # is priceable — an SDK default bump would silently change COGS.
    agent_model: str = "gpt-5.4-mini"

    # Article pipeline. The writer model drafts long-form prose (can be a
    # bigger model than agent_model); unset Exa key degrades research to
    # model knowledge instead of failing runs.
    article_writer_model: str = "gpt-5.4-mini"
    exa_api_key: str = ""
    # Skip the hero image stage entirely when False.
    article_hero_image: bool = True

    # Comma-separated list of origins allowed by the FastAPI CORS middleware.
    # If empty/unset we fall back to "*" with credentials disabled.
    web_origin: str = ""

    # When set, slowapi uses this Redis URL for distributed rate-limit storage.
    # Leave empty to fall back to in-process memory (fine for single-instance).
    rate_limit_redis_url: str = ""
    # Number of trusted reverse proxies in front of the app that append to
    # X-Forwarded-For (Modal ingress = 1). The client IP for rate limiting is
    # read this many hops from the END of XFF, so a client-supplied leading
    # value can't forge a fresh limiter identity. Raise it only if you add
    # more trusted proxy layers.
    trusted_proxy_hops: int = 1

    # Modal volume mount points.
    artifacts_dir: str = "/artifacts"
    assets_dir: str = "/assets"

    # Ideation tournament: candidates generated per video (judge picks the
    # winner). 1 = single-shot, no judge call.
    ideation_candidates: int = 3

    # Campaign budget projection: assumed cost of one in-flight piece
    # (video/article/image) whose spend hasn't landed in the ledger yet.
    # Conservative-high keeps campaigns from overshooting their budget.
    campaign_est_cost_per_piece_usd: float = 2.50

    # Maximum number of scene-asset tasks running concurrently.
    # Lower values reduce peak spend rate and provider rate-limit exposure.
    scene_fanout_limit: int = 4

    # Concurrency controls for the nightly batch scheduler.
    # pipeline_global_concurrency is passed to Modal's concurrency_limit on
    # run_pipeline — it caps the total number of live containers across the
    # entire deployment.
    pipeline_global_concurrency: int = 20
    # Maximum number of run_pipeline jobs active at once for a single user.
    pipeline_per_user_concurrency: int = 3
    # Maximum number of run_pipeline jobs active at once for a single niche.
    # 1 (the production value) is an exclusive advisory lock so character-
    # sheet writes cannot race. Values >1 are reserved; the lock stays
    # exclusive until slotted niche locks ship — the knob is read so a
    # mis-set value is visible in preflight rather than silently ignored.
    pipeline_per_niche_concurrency: int = 1

    # Sentry error reporting. Set sentry_dsn to enable; leave empty to disable.
    sentry_dsn: str = ""
    sentry_environment: str = "production"
    sentry_traces_sample_rate: float = 0.0

    # Ayrshare webhook HMAC secret. Must be set to accept webhook deliveries.
    ayrshare_webhook_secret: str = ""

    # --- Hosted product (Route A) -------------------------------------
    # When true, pipeline spend requires prepaid credit and debits it at
    # cost * billing_margin. Self-hosted deploys leave this false and
    # nothing changes.
    billing_enabled: bool = False
    billing_margin: float = 1.5
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    # Public origin for checkout redirects + email links,
    # e.g. https://app.marketer.dev
    app_url: str = ""
    # Self-host escape hatch. When False, pipeline spend is refused unless
    # billing_enabled is on (prepaid credit). Default True keeps existing
    # self-host behaviour: owner's keys, spend caps only. Public Clerk +
    # this left True is a hosted-SaaS footgun — preflight warns.
    allow_unbilled_usage: bool = True
    # First-admin bootstrap. When set, the matching Clerk email is promoted
    # to role=admin on upsert if and only if no admin exists yet. Empty =
    # no automatic promotion (SQL / existing admin UI only).
    bootstrap_admin_email: str = ""

    # --- Revenue product (revenue proof) -------------------------------
    # Scalar deal events arrive over the Admetos event bus; see the
    # ADMETOS_EVENTS_* settings above. Deals are never accepted unsigned.

    # --- Ads product (paid campaigns) ---------------------------------
    # Master switch. When false, the Ads product is inert: no Composio calls,
    # no Inngest workflows, no spend-affecting actions. Off by default so the
    # feature can ship dark and be enabled per-deploy once keys are set.
    ads_enabled: bool = False
    # Spend-affecting actions whose dollar delta meets/exceeds this threshold
    # require explicit human approval before the safe-execute layer runs them.
    ads_approval_threshold_usd: float = 50.0
    # Composio (agent tool access + per-user OAuth to ad platforms).
    composio_api_key: str = ""
    # Auth config ids per toolkit (created in the Composio dashboard). Empty =
    # that platform can't be connected.
    composio_googleads_auth_config_id: str = ""
    composio_metaads_auth_config_id: str = ""
    # Inngest (durable ad workflows). Keys from the Inngest dashboard; set
    # inngest_dev=True only against a local Inngest dev server.
    inngest_signing_key: str = ""
    inngest_event_key: str = ""
    inngest_dev: bool = False

    # --- Pluggable providers ------------------------------------------
    # Fal-hosted image-to-video models (per-niche alternative to Grok
    # Imagine). Empty key = provider unavailable; niches selecting it
    # fail with a clear error instead of silently falling back.
    fal_api_key: str = ""
    # OpenRouter (per-niche scriptwriter model choice). Empty = the stock
    # OpenAI agent_model writes every script.
    openrouter_api_key: str = ""
    # ElevenLabs: premium voiceover (per-niche voice choice) AND generative
    # background music. Empty key = both features unavailable; niches
    # selecting them fail loudly (voice) or fall back (music).
    elevenlabs_api_key: str = ""
    elevenlabs_model_id: str = "eleven_multilingual_v2"
    # Fallback voice when a niche selects ElevenLabs without a voice id
    # ("Rachel" — ElevenLabs' stock narrator).
    elevenlabs_default_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    # JSON dict of {fal_model_id: usd_per_second} correcting the pinned
    # registry prices without a code deploy, e.g.
    # '{"fal-ai/veo3/image-to-video": "0.45"}'.
    fal_price_overrides: str = ""

    # --- Per-provider concurrency backpressure (services/provider_limits.py) -
    # Bounds how many in-flight calls to a given provider this PROCESS
    # (one Modal container) makes at once, so many concurrent scenes/jobs
    # fanning out never collectively hammer one vendor past its rate or
    # concurrency cap. Process-local only — does not coordinate across
    # containers; see provider_limits.py's docstring. Defaults are
    # generous: they smooth bursts across MANY concurrent jobs, they do
    # not throttle a single job (whose own peak concurrency per provider
    # is bounded by scene_fanout_limit, well under every default below).
    # Set a value to 0 to disable that provider's gate entirely (no-op).
    fal_max_concurrency: int = 16
    elevenlabs_max_concurrency: int = 8
    openai_images_max_concurrency: int = 24
    openai_tts_max_concurrency: int = 16
    grok_max_concurrency: int = 8
    # JSON map overriding any of the per-provider fields above (or adding
    # a limit for a provider key with no dedicated field) without a code
    # deploy, e.g. '{"fal": 8, "elevenlabs": 4}'. Same defensive-parse
    # policy as fal_price_overrides: malformed JSON/values are dropped
    # (never break rendering over a concurrency knob) but logged loudly.
    provider_max_concurrency_overrides: str = ""

    # --- Wasabi S3 object storage (media library) ---------------------
    # Durable, S3-compatible home for every produced media artifact (scene
    # clips, keyframes, voiceovers, final videos). Off by default: without
    # a bucket + keys the pipeline keeps working volume-only and the
    # library simply has nothing indexed in object storage.
    wasabi_enabled: bool = False
    # e.g. https://s3.us-east-1.wasabisys.com (region-specific endpoint).
    wasabi_endpoint_url: str = "https://s3.us-east-1.wasabisys.com"
    wasabi_region: str = "us-east-1"
    wasabi_bucket: str = ""
    wasabi_access_key_id: str = ""
    wasabi_secret_access_key: str = ""
    # Presigned playback/download URL lifetime.
    wasabi_presign_expiry_sec: int = 3600

    # --- x402 agent payments (HTTP 402, stablecoin) -------------------
    # Lets agents fund their own prepaid credit over HTTP 402. Off by default;
    # inert without a pay-to address + asset. All facilitator calls are mocked
    # in tests — no real settlement in CI.
    x402_enabled: bool = False
    # CAIP-2 network id (e.g. 'base' / 'eip155:8453') the facilitator settles on.
    x402_network: str = "base"
    # USDC (or other EIP-3009) token contract address on that network.
    x402_asset: str = ""
    # Optional human token metadata for the payment envelope's `extra`.
    x402_asset_name: str = "USDC"
    x402_asset_version: str = "2"
    # The address that receives payment.
    x402_pay_to: str = ""
    # Facilitator base URL (verify + settle). Coinbase CDP or x402.org.
    x402_facilitator_url: str = "https://x402.org/facilitator"
    # Bounds on a single top-up, in USD.
    x402_min_topup_usd: float = 1.0
    x402_max_topup_usd: float = 1000.0

    # --- Context.dev brand intelligence + web extraction ---------------
    # One key powers brand lookup, page scraping (markdown + rendered HTML),
    # styleguide extraction, and structured product extraction. Empty key =
    # every feature built on it (ad creative studio, SEO auditor) reports
    # "not configured" instead of failing mid-run.
    context_dev_api_key: str = ""
    context_dev_base_url: str = "https://api.context.dev"
    context_dev_timeout_sec: float = 60.0

    # --- Ad creative studio (domain -> on-brand ad images) -------------
    # Generates a bounded "ad run" of 1:1 creatives from a public domain:
    # brand research -> one LLM planning call -> N images, each a distinct
    # creative direction rendered by a distinct image model. Off by default;
    # inert without context_dev_api_key.
    ad_creative_enabled: bool = False
    # Model that picks creative directions and writes ad copy.
    ad_creative_planner_model: str = "gpt-5.4-mini"
    # Company-level creatives per run (the rest are product-level).
    ad_creative_company_count: int = 3
    # Bounds on product-level creatives extracted from the site.
    ad_creative_product_min: int = 1
    ad_creative_product_max: int = 3
    # Maximum slots rendered concurrently within one ad run.
    ad_creative_fanout_limit: int = 3

    # --- SEO auditor (AI answer-engine readability) --------------------
    # Scores a URL 0-100 across crawlability, chunking, schema, E-E-A-T,
    # citation surface, and governance, then emits an agent-ready fix
    # prompt. Off by default; inert without context_dev_api_key.
    seo_audit_enabled: bool = False
    # Serve a stored audit for the same URL when it is younger than this.
    seo_audit_cache_ttl_sec: int = 86_400
    # Milliseconds the scraper waits for client-side JSON-LD injectors.
    seo_audit_html_wait_ms: int = 3_000

    # --- UGC studio (script + reference images -> spokesperson video) --
    # MUAPI-backed async render jobs across several video models. Off by
    # default; inert without muapi_api_key.
    ugc_enabled: bool = False
    muapi_api_key: str = ""
    muapi_base_url: str = "https://api.muapi.ai/api/v1"
    # Public origin MUAPI posts completion webhooks back to. Empty =
    # renders are reconciled by polling instead.
    muapi_webhook_url: str = ""
    # Shared secret appended to the webhook URL as ?token=... and required
    # on delivery. Empty = the webhook endpoint refuses every request.
    muapi_webhook_secret: str = ""
    # Maximum reference images accepted per render.
    ugc_max_reference_images: int = 7

    # --- Seedance 2.5 video provider (services/seedance.py) -------------
    # Text-to-video, image-to-video, first/last-frame, and omni/character
    # reference. Served by the same MuAPI gateway as the UGC studio, so an
    # unset key falls back to muapi_api_key; both empty = the provider is
    # unavailable and says so loudly rather than silently substituting.
    seedance_api_key: str = ""
    seedance_base_url: str = "https://api.muapi.ai/api/v1"
    # JSON {model_id | model_id@resolution: usd_per_second} correcting the
    # pinned registry without a deploy, e.g.
    # '{"seedance-2.5-omni-reference@720p": "0.18"}'. Same defensive-parse
    # policy as fal_price_overrides: bad values are dropped, never fatal.
    seedance_price_overrides: str = ""

    # Stock footage for motion-graphics b-roll (Pexels). Empty key = the
    # stock strategy finds nothing and every shot falls back to a generated
    # keyframe, rather than failing the render.
    pexels_api_key: str = ""

    # Transactional email (Resend). Empty key = emails silently skipped.
    resend_api_key: str = ""
    email_from: str = "marketer <notifications@marketer.dev>"

    # OpenTelemetry tracing. Leave otel_exporter_otlp_endpoint empty to
    # disable OTEL entirely (all instrumentation becomes a no-op).
    # Example endpoints:
    #   Honeycomb:  https://api.honeycomb.io/
    #   Axiom:      https://api.axiom.co/
    #   Datadog:    https://otlp.datadoghq.com/ (OTLP/HTTP)
    #   Grafana Tempo: http://localhost:4318/
    otel_exporter_otlp_endpoint: str = ""
    otel_service_name: str = "marketer-sh"
    # Comma-separated key=value pairs for OTLP auth headers, e.g.
    #   x-honeycomb-team=<key>
    #   x-axiom-dataset=marketer,authorization=Bearer <token>
    otel_exporter_otlp_headers: str = ""
    otel_traces_sample_rate: float = 1.0

    # --- OAuth 2.1 authorization server (backend/routes/oauth.py) ------
    # Public origin the authorization server identifies itself as. It is the
    # `issuer` in the discovery documents and the base of every absolute URL
    # they advertise, so it must be the origin a browser actually reaches
    # (marketer.sh), not the Modal hostname behind it. Empty falls back to
    # app_url, then to https://marketer.sh (see services/oauth.issuer()).
    oauth_issuer: str = ""
    # RFC 8707 resource indicator identifying this deployment's API. A
    # client may send `resource=` at /oauth/authorize; when it does, the
    # value must equal this (or one of the client's registered resources)
    # and it is bound to the code and to the grant. Empty = "<issuer>/api".
    oauth_resource: str = ""
    # Access-token lifetime. Short by design: refresh rotation is the
    # mechanism that keeps a connection alive.
    oauth_access_token_ttl_seconds: int = 3600
    # Refresh-token lifetime. Each rotation issues a fresh one, so this is
    # the maximum idle time before a client must send the user back through
    # consent.
    oauth_refresh_token_ttl_seconds: int = 2592000  # 30 days
    # Authorization codes and pending consent decisions both expire fast;
    # ten minutes is the RFC 6749 ceiling and there is no reason to be
    # looser.
    oauth_code_ttl_seconds: int = 600

    # --- Boot-time config health (preflight) ---------------------------
    # When True, a startup preflight check that finds any ERROR-level
    # misconfiguration (e.g. a spend-affecting feature flag on with a
    # required secret missing) raises and aborts boot. Default False:
    # preflight is visibility-only so a bad config never takes prod down
    # by itself — set True in environments where "fail loud at deploy" is
    # preferred to "fail loud in logs but keep serving."
    preflight_strict: bool = False


settings = Settings()
