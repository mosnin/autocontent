# marketer.sh

Autonomous marketing platform for AI agents: one system that ideates,
produces, publishes, and learns from marketing content across formats.

It's a **suite** — a Google-Workspace-style set of distinct products under one
shell, each with its own dashboard and focused navigation (an app switcher
jumps between them; the sidebar shows only the active product):

- **Studio** — hook-driven short-form video for TikTok / Reels / Shorts.
- **Press** — SEO-optimized long-form articles: SERP research, structured
  outline, section-parallel writing, QA scoring, metadata + JSON-LD, hero image.
- **Ads** — create, manage, and scale **paid** campaigns (Google Ads, Meta Ads)
  with agents, governed by fail-closed budget guardrails, human approvals, and
  an audit trail. See "Ads product" below.
- **Revenue**: proves which consented campaigns connect to closed revenue,
  shows the evidence behind every conclusion, and governs which closed deals
  may go back to the ad platforms as conversions. See "Revenue product" below.
- **Suite** — account-wide settings, connections, brand kit, billing, admin.

All products share the same niches, spend caps, billing, brand kit, and agent
surfaces (REST API, Python SDK, CLI, MCP server).

## Video pipeline

1. **Ideation** — pick a topic + write the hook
2. **Script** — break the topic into scenes (each scene = 1 image + 1 animation + caption beat)
3. **Visuals** — DALL-E 3 generates a keyframe per scene
4. **Animation** — Grok Imagine animates each keyframe into a short clip
5. **Voiceover** — TTS narrates the script
6. **Music** — background track is picked + ducked under VO
7. **Edit** — clips, VO, music are stitched with ffmpeg
8. **Captions** — Whisper transcribes the VO; captions are burned in
9. **QA** — two gates: a deterministic ffprobe pass on the rendered file
   (real duration covers the narration, streams present, audio not silent,
   fits the upload size limit — auto re-encoded when it doesn't) and an
   LLM content pass (hook strength, niche drift)
10. **Publish** — schedule to TikTok / Reels / Shorts

Scene keyframes are steered by a per-niche character/style reference
sheet; set a niche's `character_description` to cast your own recurring
characters (the sheet regenerates whenever the style or cast is edited).
Curated **style presets** (`/api/v1/style-presets`) offer one-click art
direction, each with an optional reference video of the style.
Failed jobs **resume** on retry — a transient provider error keeps the
already-paid script/clips/voiceover; only QA content rejections start over.

### Media library + Wasabi object storage

Every produced artifact — scene clips, keyframes, voiceovers, final
videos — is archived after render QA into the **media library**
(`media_assets`, migration 0018) and mirrored to **Wasabi S3** when
configured (`MARKETER_WASABI_*`; off by default, the library indexes the
Modal volume instead). The `/library` page lists finals and clips with
playback (presigned Wasabi URLs or volume streaming), filterable by
niche. Selecting clips creates a **remix** (`compositions`): a new video
concatenated server-side from existing clips — systemized editing
without re-paying for generation.

## Article pipeline

1. **Topic** — picked for the niche (deduped against recent articles) or supplied by the caller
2. **Research** — Exa SERP analysis of what currently ranks (degrades to model knowledge when unconfigured)
3. **Outline** — one H1, 5-10 H2s with writer notes
4. **Write** — sections drafted in parallel, E-E-A-T prose rules enforced
5. **QA** — keyword density + E-E-A-T + readability scoring; one corrective rewrite below threshold
6. **SEO metadata** — title, slug, meta description, keywords, JSON-LD (Article + FAQPage)
7. **Internal links** — suggestions against the user's prior articles
8. **Hero image** — gpt-image-1 editorial hero (optional)

Every LLM/image call in both pipelines is metered into the same
`spend_ledger` and gated by per-niche + global daily caps and prepaid
credits.

## Ads product (paid campaigns)

The Ads product lets agents run **paid** advertising — real money leaving the
user's payment method on the ad platform — so it is engineered around a strict,
**fail-CLOSED** safety model (the inverse of the fail-open content pipelines).

- **Integrations**: Admetos connections when configured (`ADMETOS_CONNECTIONS_URL`):
  Google Ads and Meta Ads are connected once in Admetos Accounts and their
  tools run through Admetos with a receipt per call; otherwise
  [Composio](https://composio.dev) for per-user OAuth to ad
  platforms (Google Ads, Meta Ads) and agent tool access (OpenAI Agents SDK
  provider); [Inngest](https://www.inngest.com) for durable, checkpointed
  background workflows (metrics sync cron, optimization, budget scaling) served
  at `/api/inngest` on the same FastAPI app.
- **Off by default**: the whole product is inert unless `MARKETER_ADS_ENABLED`
  is true *and* the relevant keys are set (`MARKETER_COMPOSIO_API_KEY`, auth
  config ids, Inngest keys). Missing packages surface as a clean `AdsDisabled`
  (409), never an ImportError or a 500. Every external call is mocked in tests —
  no real campaign can be created from CI or a dev box.
- **The money contract**: every spend-affecting action funnels through one
  choke point (`services/ad_actions_exec.py`) that (1) evaluates the
  fail-closed `AdSpendGuard` (per-account daily/monthly caps, kill-switch,
  account-wide budget ceiling, negative-budget/inactive-account guards), (2)
  parks any change above the approval threshold as a **pending approval** that a
  human must approve before it applies, (3) writes an **append-only** audit row
  for allow/deny/approval/execute, and only then (4) makes the platform call.
  Approved actions are re-guarded at execution time and are single-use (no
  replay). Agents can *propose* optimizations but can never move money alone.
- **Surfaces**: `/api/v1/ads/*` (accounts, governance, campaigns, approvals,
  actions, overview); `/ads` dashboard, `/ads/connect`, `/ads/approvals` inbox,
  `/ads/activity` audit log. Schema in migration `0015_ads.sql`
  (`ad_accounts`, `ad_campaigns`, `ad_sets`, `ad_creatives`, `ad_metrics_daily`,
  `ad_actions_log`, `ad_approvals`).

## Campaigns and the Studio

A campaign (migration 0050) is one record with a goal (a metric and a whole
number target, optionally by a date), an audience stored as an Admetos Graph
query (`search` or `neighbours`, run only through `GET
/api/v1/campaigns/{id}/audience` when the Admetos bus settings are set, never
by guessing names), a budget in integer cents (`budget` and `spent` in the
overview, USD only), channels, creative, a status and its owner.

The Studio (`src/marketer/studio/`, `/api/v1/studio/*`) generates images,
video, voice and copy through one provider-neutral port. Its adapters wrap the
existing providers (OpenAI images, Grok Imagine, OpenAI and ElevenLabs speech,
the article model for copy) and use the deployment's own keys; with no key an
adapter answers "not configured" (503) and nothing is generated or stored.
Every asset records its prompt, model, provider and cost in integer cents; the
exact cost is in `spend_ledger` (`studio_asset_id`) and counts against its
campaign's budget. Generation runs in the Modal function `run_studio_asset`.
An asset can have variants; once linked to a posted video, its reading is that
post's latest `post_metrics`, and a variant is graded winning or losing only
when every compared variant has at least 1000 exposures and the difference is
significant (`src/marketer/studio/variants.py`). Linking publishes
`asset.published`, with ids and a title only, never the prompt or the copy.

## Revenue product (proof of closed revenue)

Revenue answers one question: which of your campaigns (an Ads campaign, a
Press article, a Studio video, a Campaigns push) are followed by closed deals,
and on what evidence. It came from Callix and keeps Callix's rules. Full
reference: [`docs/REVENUE.md`](docs/REVENUE.md).

- **Marketer never owns a CRM.** A deal lives in the system that owns it and
  is named by its Admetos URN (`urn:admetos:scalar:deal:<id>`). Revenue keeps
  an append-only ledger of what sources reported about those deals, nothing
  more.
- **Sources are provider-neutral** (`src/marketer/revenue/sources.py`). Two
  ship: `scalar`, deal events from Scalar over the Admetos event bus, signed
  and verified (`signed_source`); and `api`, deals reported through the REST
  API, SDK, CLI or MCP (`api_reported`). Only signed sources count as proof by
  default. There is no Stripe source: Callix had none.
- **Fail-closed and evidence-first.** A touch is refused without attribution
  consent at the time of the touch; consent withdrawn later removes the
  credit. Subjects are opaque handles (a person URN or `sha256:`), never a raw
  email or phone. Identity is deterministic. Credit is the last (or first)
  consented touch in the window, and every run says it is descriptive and
  that incrementality is not measured. Money is integer minor units, never
  summed across currencies. Nothing is sample data.
- **Proof feeds spend.** `GET /api/v1/revenue/proof` reports `not_proven`,
  `insufficient_evidence` or `proven` for a campaign with its spend and return
  on spend. Every Ads approval that asks for more money (a budget increase, an
  activation) carries that proof in its payload, so the approver sees the
  revenue behind the request. It is evidence, never a gate: the spend guard
  still decides.
- **Conversions are governed, not sent.** Asking whether a won deal may go
  back to Google Ads or Meta Ads returns blocked (with reasons), preview
  (waiting for a person) or approved. Conversions are off by default, need
  conversion-feedback consent and an attributed run, and an approval
  re-checks the policy. Nothing is uploaded to an ad platform yet.
- **Surfaces**: `/api/v1/revenue/*`; Python SDK and MCP tools
  (`revenue_overview`, `run_revenue_attribution`, `campaign_revenue_proof`,
  ...); `marketer revenue ...` in the CLI; the TS SDK; and `/revenue`,
  `/revenue/runs`, `/revenue/conversions`, `/revenue/policy`,
  `/revenue/audit` in the app. Schema in migration `0043_revenue.sql`.

## Stack

- **Orchestration**: OpenAI Agents SDK (multi-agent handoffs)
- **Runtime**: Modal (serverless GPU + scheduled jobs + volumes)
- **Image gen**: OpenAI DALL-E 3
- **Animation**: Grok Imagine (xAI)
- **TTS**: OpenAI TTS
- **Transcription**: OpenAI Whisper
- **SERP research**: Exa
- **Video**: ffmpeg
- **Storage**: Modal volumes for clips/assets, Postgres metadata

## Multi-tenant

Every user is a Clerk identity (or an Admetos one, see below). Per-user records (`niches`, `jobs`,
`spend_ledger`) live in Postgres. Posting goes through one
Ayrshare account using per-user profile keys. Artifacts on the Modal
volume are partitioned by `user_id`. Each niche has its own daily spend
cap that the pipeline checks before every credit-spending stage.

### Sign in with Admetos (optional)

Set `ADMETOS_ISSUER`, `ADMETOS_CLIENT_ID` and `ADMETOS_CLIENT_SECRET` on
**both** the web app (Vercel) and the backend (add them to the
`marketer-clerk` Modal secret, which `modal_app.py` already mounts) to make
Admetos the only human sign-in; leave any of them unset and Clerk works as
before. Apply migration 0042 first.

- The web app runs the OIDC code flow (PKCE S256, state, nonce,
  `resource=urn:admetos:app:marketer`) in `web/lib/admetos/` and
  `web/app/api/auth/admetos/*`. Clerk is not loaded at all.
- The backend verifies the tokens (`src/marketer/admetos.py`: ES256 only,
  JWKS from discovery with an issuer match; ID token iss/aud/exp/azp/nonce;
  access token `at+jwt`, app audience, one `org`, same `sub`) and issues an
  opaque, revocable `mks_` session (`admetos_sessions`, migration 0042).
  Clerk JWTs are refused; personal access tokens keep working.
- A subject's first sign-in links to an existing account only by verified
  email with exactly one match, and ends that account's earlier sessions and
  personal access tokens and disables (does not delete) its outbound
  webhooks, all in one transaction. Records are kept per account, so a
  person has one account per org (migration 0054,
  `admetos_identities.org_id`): their first sign-in through an org opens that
  org's account, and nothing ever moves an account, or what is in it, to
  another org (the `users_admetos_org_pinned` trigger refuses it). The org
  is recorded on the account (`users.admetos_org_*`) and never grants the
  platform `admin` role.
- Back-channel logout: `POST /api/auth/admetos/backchannel-logout`
  (logout+jwt, events claim, no nonce, at most 5 minutes old, `jti` replay
  refused; revokes by `sid`, or every session of `sub`).
- Membership changes: the bus delivers Accounts' `member.removed` and
  `member.role_changed` (one `com.admetos.accounts.member.*` subscription
  per org) to `POST /api/v1/admetos/events`, signed like every bus event
  and deduped on (org, event id) (migration 0045). A removal ends the
  sessions the person opened in that org, refuses their access tokens for
  it issued until the removal, and stops recording the org on their
  account; a role change updates `admetos_org_role` on an account still
  mapped to the org and maps none. Both are written to `admin_audit_log`
  as `admetos:accounts`. The account itself stays the person's.
- Erasure: `com.admetos.accounts.person.erased` (ADR 0020, one
  `com.admetos.accounts.person.*` subscription per org, same endpoint) ends
  access in that org as a removal does, then, once, erases the copy of the
  person from every account they hold: Admetos sessions, personal access tokens and OAuth
  grants are deleted, webhooks disabled, notification email off, the
  Ayrshare profile key cleared, the email replaced by an unroutable
  `.invalid` address, and every stored copy of the address in audit, ads
  and revenue rows reads "Former member". `users.erased_at` (migration
  0046) refuses any later sign-in, session or token. The work in the
  account is kept, and so is the Admetos link (ids only), so the person's
  other orgs' events still find it.
- Membership changes apply newest first (migration 0048), whatever order
  they arrive in: Accounts stamps `membershipVersion` on `member.removed`,
  `member.role_changed` and `person.erased` and on a token's `org` claim,
  and Marketer keeps the newest version it applied per (org, person) in
  `admetos_membership_marks`, a row that outlives the membership. An older
  change, or an unstamped one once a stamped change applied, is recorded,
  audited with `stale: true` and ignored; an erasure applies whatever its
  version. A sign-in or person token older than the mark is refused, and a
  token never moves the mark.
- Org and agent lifecycle (migration 0047, one exact-type subscription
  each, same endpoint): `installation.removed` for `marketer` ends the
  org's Admetos sessions and refuses its person and agent tokens until a
  sign-in through the org shows Marketer is installed again;
  `organization.deleted` does that for good, refuses sign-in through the
  org, and maps no account to it. `agent.revoked` (Accounts) and Govern's
  `agent.deleted` refuse that agent's tokens for the org for good; Govern's
  `agent.status_changed` refuses them for any status but `active`, and
  `active` lifts only an older Govern status block. Admetos's events spec
  says the two org events cannot reach the app being removed or a deleted
  workspace's apps; Marketer handles them anyway. Audited as
  `admetos:accounts` or `admetos:govern`.
- Events out (migration 0049, `src/marketer/admetos_outbox.py`): for an
  account mapped to an org, Marketer publishes
  `com.admetos.marketer.campaign.created`, `campaign.updated` (a status
  move) and `asset.published` (an article went live, or Ayrshare confirmed
  a video posted). Each event is written to `admetos_outbox` in the same
  transaction as the change and sent by the minute Modal job with a
  machine token (`events:publish`); outages are retried on the contract's
  schedule (eight attempts, 30 seconds doubling, capped at an hour), a
  refusal is a dead letter kept 30 days, listed and put back with
  `scripts/admetos_outbox.py`. Cards carry ids and titles only. The
  manifest's `objects` name campaign, ad_campaign, article, video and
  asset (a Studio asset), each opening its own page. Reading a campaign's
  audience from the Admetos Graph uses a machine token with `events:read`.
- [Orbit campaign deliveries](docs/ORBIT.md) use optional account-scoped draft request IDs. One request creates one campaign and one outbox event, even across concurrent deliveries.
- Hosted MCP: `POST /api/mcp` (public URL `https://www.marketer.sh/api/mcp`,
  forwarded by a `next.config.js` rewrite) serves the same tools as
  `marketer-mcp` over Streamable HTTP, stateless JSON, for the Admetos MCP
  gateway. It accepts a personal access token or an Admetos `at+jwt` access
  token (same checks as the REST API): a person's token acts as that
  person's account in the token's org, only while the account is recorded in
  it; an agent's acts for the one account its org maps to, and is refused,
  saying why, when no one or more than one person there uses Marketer.
  `context:read` runs read tools, `context:write` everything else, and each
  tool's API call is checked again with the same bearer. Every tool's effect
  (`read`, `write`, `destructive`, `external` for anything that spends or
  posts, `billing` for new money) lives in `src/marketer/mcp_policy.py`,
  which the manifest's `mcp.tools` must match; a tool missing from it cannot
  be registered.
- An agent never releases or loosens a person's hold: it cannot approve a
  post held for approval, decide the approval inbox or ad spend approvals,
  turn off a niche's approval before posting, raise a niche or ad account
  cap, turn off an ad kill switch, change the account's spend cap, or mint
  or revoke a personal access token. It can lower a niche or ad account cap,
  turn approval before posting on and turn a kill switch on. A niche an
  agent makes waits for approval before posting, and its cap can be no
  higher than the highest cap on the person's live niches or the account's
  cap. Campaign budgets sit under those caps and are not a way around them.
  What an agent makes (campaigns,
  jobs, articles, image posts, studio assets, ad campaigns), the spend those
  run up and its ad actions carry its `agent_id` (migration 0055).
- Manifest: `web/public/.well-known/admetos-app.json` (id `marketer`), checked
  against the `@admetos/contracts` schema in `tests/test_admetos_manifest.py`.
  Register its redirect and back-channel URIs with the issuer.

## Layout

```
src/marketer/
  config.py            # env + settings (db url, clerk, secrets)
  db.py                # asyncpg pool
  pipeline.py          # run_job(user_id, niche_id, platform)
  orchestrator.py      # OpenAI Agents SDK wiring
  agents/              # one agent per LLM stage (video)
  articles/            # article pipeline (research, outline, write, QA, SEO)
  services/            # provider clients (DALL-E, Grok, ffmpeg, ...)
  models/              # pydantic schemas (User, Niche, Job, SpendEntry, ...)
  repos/               # asyncpg repositories (users, niches, jobs, articles, spend)
  storage/             # Modal volume layout helpers
backend/               # FastAPI on Modal — REST surface for the web UI
  main.py
  auth.py              # Clerk JWT verification
  routes/              # users, niches, jobs
web/                   # Next.js (App Router) + Clerk
  app/                 # /, /home, /campaigns, /calendar, /library
  lib/api.ts           # JWT-attaching fetch client
db/migrations/         # plain SQL, applied in filename order
modal_app.py           # Modal entry: run_pipeline, nightly_batch, api (ASGI)
```

## Running

```bash
# 0. Configure env (see .env.example) — MARKETER_DATABASE_URL at minimum.

# 1. Apply all migrations via the yoyo runner (never psql a single file —
#    that bypasses yoyo's bookkeeping and breaks later `marketer-migrate up`).
modal run modal_app.py::apply_migrations        # or locally: marketer-migrate up

# 2. Deploy the Modal app (pipeline + FastAPI)
modal deploy modal_app.py

# 3. Pre-warm onboarding voice previews (one-time)
modal run modal_app.py::prewarm_voice_previews

# 4. Start the web UI
cd web && npm install && npm run dev
```

See `db/README.md` for the full migration workflow (status, rollback, CI gate).

### Optional provider keys

Everything below ships dark: without the key the feature is disabled (or
falls back) and the rest of the platform is unaffected. Set them as
`MARKETER_*` env vars / Modal secrets:

| Key | Unlocks |
| --- | --- |
| `MARKETER_FAL_API_KEY` | Fal video models (Kling, Veo 3, Sora 2, Hailuo, Luma, Pixverse, Wan) + OmniHuman lip-synced UGC avatars |
| `MARKETER_OPENROUTER_API_KEY` | Per-niche scriptwriter model choice (Claude, GPT, Gemini, DeepSeek, Llama) |
| `MARKETER_ELEVENLABS_API_KEY` | ElevenLabs voices (`voice_provider='elevenlabs'`) **and** generated background music (`music_provider='auto'/'generated'`) |
| `MARKETER_PIXABAY_API_KEY` | Stock music fallback chain |
| `MARKETER_WASABI_*` (`wasabi_enabled=true`, endpoint, region, bucket, keys) | Durable object storage for every produced artifact + template reference mirroring |
| `MARKETER_FAL_PRICE_OVERRIDES` | JSON `{model_id: usd_per_second}` correcting pinned fal prices without a deploy |
| `MARKETER_SEEDANCE_API_KEY` | Seedance 2.5 video (text-to-video, image-to-video, first/last frame, omni/character reference); falls back to `MARKETER_MUAPI_API_KEY` |
| `MARKETER_SEEDANCE_PRICE_OVERRIDES` | JSON `{model_id\|model_id@resolution: usd_per_second}` correcting pinned Seedance prices without a deploy |
| `MARKETER_CONTEXT_DEV_API_KEY` | Brand research + web extraction — required by the ad creative studio and the SEO auditor |
| `MARKETER_MUAPI_API_KEY` | UGC studio render jobs |

Deploy checklist when bumping to this version: `marketer-migrate up`
(migrations through 0023), `modal deploy modal_app.py`, then set any new
keys above.

## Creative surfaces (ported feature suite)

A wave of focused creation tools, each a self-contained package under
`src/marketer/` with its own repo module, route module, and migration.
They all follow the same architecture contract:

- **One vendor seam per vendor.** Context.dev calls (brand data, page
  markdown, rendered HTML, styleguide, structured extraction) go through
  `services/context_dev.py`; MUAPI render jobs through `services/muapi.py`.
  No feature fetches a researched or audited site directly.
- **Metered like everything else.** Every LLM/image/video call runs
  through `SpendContext` — per-niche daily cap, optional global cap,
  prepaid credits — and fan-out is bounded.
- **Fail-closed config.** A feature whose flag is off or whose key is
  missing answers `409`, never a 500; boot preflight reports the
  misconfiguration (`services/preflight.py`).
- **Catalogs are pure data.** Creative directions, cinema presets, video
  formats, headshot styles, and model capability tables are import-safe
  pure modules with no I/O, so pipelines can consume them directly.

| Surface | Package | API | What it does |
| --- | --- | --- | --- |
| Ad creative studio | `adcreative/` | `/api/v1/ad-creatives` | Public domain → brand research → one planning call → 4-6 on-brand 1:1 ads, each a distinct creative direction on a distinct image model |
| SEO auditor | `seoaudit/` | `/api/v1/seo-audits` | URL → 0-100 AI answer-engine readability score across six weighted categories + an agent-ready fix prompt |
| UGC studio | `ugc/` | `/api/v1/ugc` | Script + reference images → vertical spokesperson video via async provider jobs (secret-gated webhook + polling reconcile) |
| Micro-drama | `drama/` | `/api/v1/dramas` | Idea → screenplay → locked cast portraits → per-shot keyframes/clips → stitched short with character consistency |
| Cinema presets | `cinema/` | `/api/v1/cinema` | Cinematography catalog (lenses, stocks, grades) + deterministic structured prompt composer |
| Design agent | `design/` | `/api/v1/design` | Brief → validated, bounded, inspectable plan → step-by-step canvas execution with per-step retry |
| Brand personas | `personas/` | `/api/v1/personas` | Reusable brand voice (extends the brand kit) with injection-fenced chat and a locked visual reference |
| Headshot studio | `headshots/` | `/api/v1/headshots` | Source photos + a style → a batch of consistent portraits; also mints a reusable AI actor for UGC and drama |
| Motion graphics | `motion/` | `/api/v1/motion` | Narration → timed beats → beat-aligned b-roll (generated or stock) + kinetic type, composited to one MP4 |
| Video formats + trends | `formats/`, `research/` | `/api/v1/formats` | Six selectable beat contracts (explainer, myth-buster, what-if, listicle, tutorial, UGC testimonial), a per-model gotchas KB the prompt builders consult, and niche trend research |
| Scheduled posts | `scheduling/` | `/api/v1/scheduled-posts` | Hand-authored posts with per-platform variants, recurring slots, CSV import, and an idempotent dispatch loop |
| Article CMS | `cms/` | `/api/v1/cms` | Editing with append-only revisions, guarded publication states, DB-enforced public slugs, collections, bulk topic queueing |
| Seedance 2.5 | `services/seedance.py` | MCP tools | Text-to-video, image-to-video, first/last-frame, and omni/character reference behind the pluggable provider seam |

Two of these upgrade existing surfaces rather than standing alone: a
niche's `video_format` steers the scriptwriter through the beat contract
it will be graded against, and scheduled posts join the unified
`/calendar` feed.

## Platform surfaces

Beyond the two content pipelines, the product ships:

- **Content calendar** — `GET /api/v1/calendar` and a `/calendar` agenda
  view unify scheduled video posts and article activity in one feed.
- **Brand kit** — a reusable brand identity (name, tone, banned words,
  hashtags, accent color) that both seeds one-sentence channel drafts and
  steers the article writer (blended into the tone the outliner, section
  writers, and QA all see) so new channels *and* long-form content come out
  on-brand. `GET/PUT /api/v1/brand-kit`, `/settings/brand`.
- **Content repurposing** — `POST /api/v1/articles/{id}/social` turns a
  finished article into platform-native posts (X, LinkedIn, Instagram,
  Facebook, newsletter) in one metered call; surfaced on the article page
  and via the SDK/MCP `repurpose_article`.
- **Outbound webhooks** — register HTTPS endpoints that receive
  HMAC-SHA256-signed event deliveries (`job.done/failed/awaiting_approval`,
  `article.done/failed`). Fully fail-open; managed at `/settings/webhooks`.
- **Admin console (SOC2-minded)** — `/admin/*` behind a DB-checked `admin`
  role: platform overview, user management (suspend, role, credit grants),
  an **append-only audit log** of every privileged action (actor, target,
  IP, UA), feature flags, and a system-health panel. Suspended accounts are
  refused in the auth path itself.
- **Data & privacy (GDPR)** — one-click data export
  (`GET /users/me/export`) and account erasure (`DELETE /users/me`, FK
  cascade) at `/settings/privacy`.
- **Spend controls everywhere** — per-niche daily cap, optional per-user
  global cap, prepaid credits; every LLM/image/video/TTS call metered to a
  ledger and gated race-safely.
- **x402 agent payments** — agents fund their own prepaid credit over HTTP
  402 (Coinbase's protocol). `POST /api/v1/x402/credits` answers `402` with a
  payment envelope, then verifies + settles the `X-PAYMENT` via a facilitator
  and credits the caller's balance idempotently (keyed on the on-chain
  settlement id). Off by default; see the x402 config in `config.py`.
- **Legal** — a full `/legal` surface (Terms, Privacy, Acceptable Use,
  Cookies, Subprocessors, DPA, Refund), text-first with no decorative icons.
- **Workspace suite** — the app is a Google-Workspace-style set of distinct
  products (Studio / Press / Ads / Revenue / Suite) with an app switcher; each has its
  own dashboard and focused nav.

## Testing

`pytest` runs ~395 unit tests (stubbed pools) plus a real-Postgres
integration suite (`tests/integration/`) that exercises the money and admin
paths — credit-purchase idempotency, atomic debit + ledger, spend-cap
summation, append-only audit, and GDPR erasure cascade. The integration
tests skip when `MARKETER_DATABASE_URL` is unset and run automatically in CI
(which provisions Postgres). `sitemap.xml` + `robots.txt` ship for the
marketing site.

## Roadmap

Publishing integrations (WordPress, Ghost, Medium, Shopify, Dev.to),
Google Search Console-backed performance attribution, competitor
monitoring, topic clusters, per-client brand kits + team seats for
agencies, and semantic dedup memory.
