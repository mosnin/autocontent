# Revenue

Revenue is the fourth product in the suite. It proves which consented
campaigns connect to closed revenue, shows the evidence behind every
conclusion, and governs which closed deals may go back to the ad platforms
as conversions. It came from Callix, a separate app on Convex, and keeps
Callix's contracts: deterministic identity, consent per purpose, descriptive
(never causal) attribution, a cohort guard, and a fail-closed conversion
policy.

## What it is not

- **Not a CRM.** Marketer stores what a source reported about a deal (its
  URN, state, value and close time), append-only. The deal itself, its
  people and its history stay in the system that owns them.
- **Not a causal claim.** Every run is `descriptive_attribution` with
  `incrementality: not_measured`, and its `limitations` say so in words.
- **Not a sender.** A conversion decision is a record a sender would act
  on. Nothing is uploaded to Google Ads or Meta Ads yet.

## Objects

All tables are user-scoped, in migration `0043_revenue.sql`.

| Table | What a row is | Mutability |
|---|---|---|
| `revenue_consents` | a subject's consent for one purpose (`attribution`, `conversion_feedback`) at one time | append-only; a revocation is a new row |
| `revenue_touches` | one consented contact between a subject and a Marketer campaign | append-only, idempotent on `idempotency_key` |
| `revenue_outcomes` | one report of a deal's state from one source | append-only, deduped on `(source, event_id)`; the newest report per deal wins |
| `revenue_runs` | one attribution run, its input fingerprint and full result | append-only |
| `revenue_conversions` | the current decision for (deal, destination) | blocked and preview may change; approved is final |
| `revenue_policies` | the account's policy | one row, every change audited |
| `revenue_audit` | policy changes, consents, deals, runs, decisions | append-only |

A **subject** is an opaque handle: a person URN
(`urn:admetos:scalar:contact:<id>`) or `sha256:<64 hex>`. Anything that looks
like an email address or phone number is refused.

A **campaign** is a Marketer object named by URN:
`urn:admetos:marketer:<ad_campaign|article|video|campaign>:<id>`, mapping to
the Ads, Press, Studio and Campaigns products. A touch on a campaign the
caller does not own is refused.

## Rules

- A touch needs attribution consent granted at or before the touch, and
  still in force when the run is computed. Otherwise the deal is reported
  as `consent_missing` or `consent_withdrawn`, never silently credited.
- Touch fields are filtered by an allowlist (`utm_*`, `gclid`, `fbclid`,
  `landing_path`, `referrer_origin`); emails and phone numbers inside a
  value are redacted, and anything that looks like a secret drops the field.
- A won deal is credited to the last (or first) consented touch for the same
  subject within the window before it closed. Each deal carries its evidence
  chain: deal, person, consent, touches, credit.
- Revenue totals are per currency in integer minor units and are never
  summed across currencies.
- A campaign is `proven` only with at least `min_outcomes_for_proof` won
  deals credited to it from signed sources (unless the policy accepts
  unsigned ones); fewer is `insufficient_evidence`, none is `not_proven`.
- Viewing a run reconciles it against the ledgers it was computed from and
  reports `revenue_mismatch`, `outcome_missing` or `touch_missing`.
- A conversion is blocked unless the kill switch is off, the deal is won and
  attributed in the latest run, the subject granted conversion-feedback
  consent, and (by default) the source is signed. With approvals on it waits
  for a person, and approving evaluates the policy again.

## Policy

| Field | Default | Meaning |
|---|---|---|
| `deliveries_enabled` | `false` | the conversion kill switch |
| `require_approval` | `true` | a person approves each conversion |
| `require_signed_source` | `true` | only signed sources count as proof |
| `min_outcomes_for_proof` | `3` | deals needed before a campaign is proven |
| `attribution_model` | `last_eligible_touch` | or `first_eligible_touch` |
| `window_days` | `30` | how far back a touch may be |

## Sources

`RevenueSource` (`src/marketer/revenue/sources.py`) is the provider-neutral
interface. A source names itself, says whether it is configured, and states
its evidence level. Adding one means a new adapter there and nothing else.

### `api`

`POST /api/v1/revenue/outcomes` (also the SDK, CLI and MCP). Always
available, recorded as `api_reported`.

### `scalar`

Scalar owns deals. Marketer cannot call Scalar's API (an Admetos machine
token only reaches its own app or the event bus), so the adapter consumes
deal events delivered by the bus to
`POST /api/v1/revenue/sources/scalar/events`.

- Verified with the bus signature: header
  `admetos-signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>." + body)>`,
  accepted for five minutes, against any secret in
  `MARKETER_REVENUE_SCALAR_WEBHOOK_SECRETS`. Unset: 503. Bad or stale: 401.
- The envelope's `orgid` must map to exactly one Marketer account through
  Sign in with Admetos (`users.admetos_org_id`); otherwise 404.
- Redeliveries are no-ops (deduped on the envelope `id`).

The event contract Marketer reads (Scalar does not publish these events yet,
and its pipeline entries carry no deal value yet; this is the shape to
publish):

```json
{
  "specversion": "1.0",
  "id": "evt_...",
  "type": "com.admetos.scalar.deal.won",
  "source": "adm://scalar",
  "subject": "urn:admetos:scalar:deal:<id>",
  "orgid": "<admetos org id>",
  "time": "2026-11-20T10:00:00Z",
  "data": {
    "links": [{ "urn": "urn:admetos:scalar:contact:<id>", "rel": "about", "is": "person" }],
    "deal": {
      "stage": "won",
      "value_minor": 480000,
      "currency": "USD",
      "closed_at": "2026-11-20T09:00:00Z"
    }
  }
}
```

Accepted types: `com.admetos.scalar.deal.updated`, `.won`, `.lost`. A
`stage` other than `won` or `lost` is recorded as `open`.

## Where it meets the rest of Marketer

- **Ads.** A budget increase or an activation that needs approval carries
  `revenue_proof` in the approval payload (`services/revenue_signal.py`). It
  is evidence for the approver and never allows or denies anything; if it
  cannot be computed it says `unavailable` and the Ads path carries on.
- **Spend.** Proof reports Marketer's own spend on the campaign over the
  window (ad metrics for Ads campaigns, the spend ledger for Campaigns and
  Studio) and return on spend from that.
- **Agents.** Every route has an SDK method and an MCP tool of the same name
  (`api_coverage.py` keeps them in step). Agents can record and read; an
  approval on a policy that requires a person is re-checked by the API.

## Not ported from Callix

Callix's call sources (Twilio, CallRail, iClosed) were not ported: they are
call ingestion, not revenue sources, and Marketer has no call product. The
Callix app is unchanged and its README points here.
