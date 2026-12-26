# Environment variables

There are five independent settings surfaces. A key in one does not automatically reach another. Configure managed sign-in consistently on both the API and web app. Follow the [Admetos release procedure](ORBIT-UPGRADE.md) before upgrading an existing deployment.

| # | Surface | Where it is set | Scope |
|---|---|---|---|
| 1 | FastAPI backend | `.env` / Modal secrets | `MARKETER_` settings and unprefixed Admetos fields |
| 2 | Next.js web app | `web/.env.local` / Vercel | Web origin, API origin and sign-in |
| 3 | SDK / CLI / MCP client | the caller's shell | 2 |
| 4 | Modal deployment | `modal secret create` | 7 named secrets |
| 5 | Tests / CI | GitHub Actions | 4 |

---

## 1. Minimum to boot

For managed sign-in, set `ADMETOS_REQUIRED=true`, `ADMETOS_ISSUER`, `ADMETOS_CLIENT_ID` and `ADMETOS_CLIENT_SECRET` on both the API and web services. In Modal, use `marketer-extra`. The web service reads them as private build and runtime variables. The database, provider and origin settings still apply. Clerk keys are only used in legacy sign-in mode.

Every setting in `config.py` has a default and nothing raises at import,
so the app **starts with nothing set** and features fail closed instead.
That makes "what do I actually need" non-obvious. Only these have no
graceful degradation:

```bash
MARKETER_DATABASE_URL=postgresql://...  # pooled; db.py get_pool() raises without it
MARKETER_DATABASE_DIRECT_URL=...        # unpooled; migrations only, falls back to the above
MARKETER_OPENAI_API_KEY=sk-...         # the only preflight ERROR
MARKETER_CLERK_JWKS_URL=https://<app>.clerk.accounts.dev/.well-known/jwks.json
MARKETER_CLERK_ISSUER=https://<app>.clerk.accounts.dev
```

Plus, for the web app:

```bash
NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY=pk_...   # read at BUILD time
CLERK_SECRET_KEY=sk_...                    # read by middleware.ts
NEXT_PUBLIC_API_BASE_URL=https://<api>     # the proxy's forward target
```

**To render a video end to end** you also need an animation provider and a
voice: `MARKETER_XAI_API_KEY` (the default backend) or
`MARKETER_FAL_API_KEY`, plus `MARKETER_ELEVENLABS_API_KEY`.

### Don't take this list on faith

The codebase reports its own answer for your environment:

```bash
python -c "import sys;sys.path.insert(0,'src');\
from marketer.services.preflight import run_preflight;\
r=run_preflight();print(r.overall_status);\
[print(c.to_dict()['status'], c.to_dict()['capability'], c.to_dict()['message'][:90]) for c in r.checks]"
```

Against a completely empty environment it returns **19 checks, 1 error,
and several warnings** — error: OpenAI; warnings include Grok, fal,
OpenRouter, ElevenLabs voice, generated music, and unset WEB_ORIGIN.
Everything else reports `ok` because it is feature-flagged off.

`MARKETER_PREFLIGHT_STRICT=true` turns those warnings into a hard startup
failure.

---

## 2. Backend — all 100 settings

`src/marketer/config.py` sets `env_prefix="MARKETER_"`.

> **`OPENAI_API_KEY` is not read. `MARKETER_OPENAI_API_KEY` is.**
> The prefix applies to every setting without exception. An unprefixed
> name is silently ignored, which looks identical to a missing key.

The full annotated list is `.env.example` at the repo root — all 98,
grouped, with defaults and what breaks without each. Copy it to `.env`.

Revenue's Scalar source runs on the Admetos event bus and reads the
unprefixed `ADMETOS_EVENTS_URL` and `ADMETOS_WEBHOOK_SECRET_KEY` (32 bytes,
base64), plus optionally `ADMETOS_EVENTS_WEBHOOK_URL`, beside the three
Sign in with Admetos settings. Any of them missing means the Scalar source
refuses every delivery (503), the Accounts membership endpoint
(`/api/v1/admetos/events`) answers 404, and nothing subscribes; see
[`REVENUE.md`](REVENUE.md).

Marketer's own events (campaigns, published articles and videos) need only
`ADMETOS_EVENTS_URL` beside the three sign-in settings, not the webhook key.
Without them nothing is queued.

Admetos research (Admetos ADR 0033) reads the unprefixed `RESEARCH_URL`
beside the same three settings. With it, the MCP tools `research_web`,
`catalog_search`, `catalog_describe` and `catalog_call` work, and trend
research takes its sources from research before Exa. Marketer calls with a
machine token for the account's org (scopes `research:read research:run
catalog:call`), and research charges that org's Admetos wallet, not
Marketer's credit. Unset, those tools answer 501 and trends use Exa.

Admetos connections (Admetos ADR 0035) read the unprefixed
`ADMETOS_CONNECTIONS_URL` beside the same three settings. With it and
`MARKETER_ADS_ENABLED`, an account linked to an Admetos org connects Google
Ads and Meta Ads in Admetos Accounts (its org's connections page), not
through Composio: Marketer stores only which toolkit it is, reads whether it
may use it from `GET /v1/toolkits`, builds agent tools from the schemas
`GET /v1/tools` publishes, and runs them with `POST /v1/execute`, naming the
person it acts for. It calls with a machine token for the org (scopes
`connections:read connections:use`); every run leaves a receipt in Admetos.
Disconnecting in Marketer only stops Marketer using it; the connection itself
is removed in Accounts. Unset, or for an account with no Admetos org, ads use
Composio as before.

---

## 3. Web app

Set in `web/.env.local` locally, or the Vercel project env.

| Variable | Read by | Notes |
|---|---|---|
| `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` | `@clerk/nextjs` | Legacy sign-in requires this at build time |
| `CLERK_SECRET_KEY` | `middleware.ts` | Required for legacy sign-in |
| `NEXT_PUBLIC_CLERK_SIGN_IN_URL` | `middleware.ts` / Clerk | `/sign-in`. Unset, `auth.protect()` rewrites to `/_not-found` (logged-out `/dashboard` 404). Hardcoded in middleware too. |
| `NEXT_PUBLIC_CLERK_SIGN_UP_URL` | Clerk | `/sign-up` |
| `NEXT_PUBLIC_API_BASE_URL` | Public backend origin | Takes precedence if both settings exist |
| `MARKETER_API_BASE_URL` | Backend origin for the server, MCP, OAuth, event rewrites and sign-in | Vercel can use this setting alone. Use a plain HTTPS origin. No paths, credentials or queries. Rebuild after changing it. |
| `NEXT_PUBLIC_SITE_URL` | `app/robots.ts`, `app/sitemap.ts` | Canonical origin for SEO output |

For managed deployments configure the four private Admetos fields in section 1 and the canonical `NEXT_PUBLIC_SITE_URL`. Rebuild when the API origin changes.

---

## 4. SDK / CLI / MCP client — 2

These are for *calling* the API, not running it. Read from the caller's
shell by `sdk.py`, `cli.py` and `mcp_server.py`; both must be set or the
CLI exits with an error naming them.

```bash
MARKETER_API_BASE_URL=https://<your-api>
MARKETER_API_TOKEN=mkt_...        # created in Settings -> API tokens
```

Tokens are stored hash-only (`repos/tokens.py`), so the plaintext is
shown once at creation and cannot be recovered.

---

## 5. Modal deployment

Modal auth is not an env var:

```bash
modal token set --token-id <id> --token-secret <secret>
```

`modal_app.py` mounts **seven** named secrets, app-wide:

| Secret | Supplies |
|---|---|
| `marketer-openai` | `MARKETER_OPENAI_API_KEY` |
| `marketer-xai` | `MARKETER_XAI_API_KEY` |
| `marketer-ayrshare` | `MARKETER_AYRSHARE_API_KEY` |
| `marketer-database` | `MARKETER_DATABASE_URL`, `MARKETER_DATABASE_DIRECT_URL` |
| `marketer-clerk` | `MARKETER_CLERK_JWKS_URL`, `MARKETER_CLERK_ISSUER` |
| `marketer-extra` | Private managed sign-in and event settings, `MARKETER_WEB_ORIGIN`, `MARKETER_APP_URL`, billing/Stripe, Clerk audience, hosted-safety flags, Resend, Sentry, bootstrap admin |
| `marketer-providers` | fal, ElevenLabs, OpenRouter, Exa, Wasabi, Composio, Inngest, Context.dev, MuAPI, Pexels, Pixabay |

```bash
modal secret create marketer-openai MARKETER_OPENAI_API_KEY=sk-...
# ...one per row above
```

Both extra secrets are mounted. They must **exist** in the Modal
workspace (empty values are fine) or the next deploy fails. Fill keys
in the dashboard; they reach production on the following deploy
without another code change.

A remaining owner gap: the secrets exist in code but the *values* are
still owner-held (Stripe, Wasabi, OpenAI, …). Creating empty
placeholders is required before `modal deploy` after this change.

---

## 6. Tests and CI

| Variable | Used by |
|---|---|
| `MARKETER_DATABASE_URL` | `tests/integration/*` — they skip when unset |
| `MARKETER_RUN_LIVE_EVALS` | `tests/evals/test_live_agent_evals.py`; off by default because it spends real money |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | the Postgres service container in GitHub Actions |
| `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` | the web build step in CI — a placeholder is enough |

Migrations read `MARKETER_DATABASE_URL` directly rather than through
settings, so `scripts/migrate.py` works before the app is configured:

```bash
python scripts/migrate.py   # applies db/migrations via yoyo
```

---

## Verified vs not

Everything here is read from source: `config.py`, `db.py`,
`services/preflight.py`, `modal_app.py`, `sdk.py`, `cli.py`,
`mcp_server.py`, `scripts/migrate.py`, the `web/` tree and
`.github/workflows/`. The preflight numbers come from actually running it
against an empty environment.

**Not verified:** no one has booted this stack against a real database or
Clerk instance from these notes. If something is wrong, that is where it
will be.
