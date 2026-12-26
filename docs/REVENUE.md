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

The user-scoped tables come from `0043_revenue.sql`, `0044_admetos_bus.sql`,
`0052_opportunity_attribution.sql` and `0053_retests.sql`.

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

Scalar owns contacts, deal history and qualification decisions. Marketer
owns campaign variants, spend and attribution. Admetos carries six signed
events to `POST /api/v1/revenue/sources/scalar/events`. All six types begin
with `com.admetos.scalar.`.

| Event suffix | Ledger action |
|---|---|
| `deal.won` | Record a closed win with the reported value and currency. |
| `deal.lost` | Retain the outcome and exclude it from booked revenue. |
| `deal.corrected` | Apply the newer observation at the original close date. Holds without a known close date earn no credit. |
| `deal.reopened` | Return to open state and withdraw previously booked credit. |
| `response.attributed` | Record a single campaign touch for a valid creative reference and an explicit attribution grant. |
| `opportunity.reviewed` | Bind a response to one deal. The highest valid review revision controls qualification. |

**Ordering and permission.** A review may arrive before the form. Both carry
the same receipt. The reference must already have been issued in that org
when the form was completed. Marketer rejects conflicting bindings and
excludes withdrawn permission. Attribution never grants outreach or feedback
permission. An agent can inspect `list_creative_versions`,
`campaign_opportunities` and `campaign_retest`. A person issues a reference
for a specific campaign, creative and fingerprint. An edited creative needs
a new reference. Reports compare mature cohorts and require complete spend
coverage before quoting a cost per qualified opportunity.

**Release check.** Apply the two additional migrations before enabling the
new receiver. Register the updated manifest and refresh installation grants
before creating subscriptions. Set the public origin to
`https://www.marketer.sh`. Verify a single active account maps to each
receiving organization. Test in a disposable environment with the lab
described in Scalar's `scripts/admetos-lab/README.md`. The optional second
checkout exercises this receiver with the original signed bytes, reversed
arrival and a second copy of each delivery.

**Subscribing.** The bus delivers only to subscriptions an app made through
its API, per org. `marketer.admetos_bus.ensure_subscriptions(org)` gets a
machine token (client credentials, `resource=urn:admetos:events`,
`scope=events:subscribe`), lists the org's subscriptions, keeps the ones
whose secret Marketer holds and whose endpoint is current, deletes the rest
(secret lost, endpoint moved, duplicates, turned off), and creates one per
event type, plus `com.admetos.accounts.member.*` and
`com.admetos.accounts.person.*` subscriptions delivered to
`/api/v1/admetos/events` (membership changes and erasure; see the README). A
delivery verifies only against the secret of the subscription that carries
its kind of event. The signing secret the bus returns once is stored sealed in
`admetos_subscriptions` (AES-256-GCM under `ADMETOS_WEBHOOK_SECRET_KEY`,
additional data `<org>/<subscription>`). It runs after every Sign in with
Admetos (in the background), daily (`ensure_admetos_subscriptions` on
Modal), and on demand (`python scripts/admetos_subscriptions.py [org]`).
The manifest declares `events:subscribe` and every filter under
`events.subscribes`, which is what an install grants. Every call to Admetos
carries a `traceparent` and logs `admetos: <METHOD> <path> trace=<id> ->
<status>`. A request from Admetos (a bus delivery, back-channel logout, a
sign-in) continues the trace its own `traceparent` names
(`admetos_bus.continue_trace`), so the calls it makes back are spans of it.

**Verifying.** Header
`admetos-signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>." + body)>`
(Admetos `docs/specs/events.md`), accepted for five minutes, against the
key for the exact event type and delivering org. Bus not configured:
503. Missing, malformed, stale or wrong signature: 401. Over 128 KiB: 413.
`source` must be `adm://scalar` and the card state must agree with the type
(`done` for won, `canceled` for lost), or 422.

**Filing.** The envelope's `orgid` must map to exactly one Marketer account
through Sign in with Admetos (`users.admetos_org_id`). A verified event for
any other org is acknowledged (`202`, `accepted: false`) and dropped, so the
bus does not retry it into a dead letter. Redeliveries are no-ops (deduped
on the envelope `id`).

Marketer reads these fields from deal events.

| Envelope | Marketer |
|---|---|
| `type` `...deal.won` / `...deal.lost` | `state` `won` / `lost` |
| `subject` `urn:admetos:scalar:deal:<id>` | `source_ref` |
| `data.links[]` with `rel: about`, `is: person` | `subject` (the contact URN) |
| `data.amount` (integer minor units), `data.currency` | `value_minor`, `currency` |
| `data.object.title` | `title`, for display only |
| `time` and `data.revision` | `observed_at` identifies the logical revision, in integer epoch milliseconds |
| `data.closedAt` | `closed_at` remains fixed when a value changes. A reopened deal has no close time. |

**Money.** Scalar's `amount` is in the minor units of its currency (ISO
4217 exponent). Marketer counts hundredths, so the amount is scaled by the
currency's exponent (`creditable_value` in `sources.py`). A deal is kept on
the ledger but marked not creditable, with the reason, when:

- `no_amount`: Scalar published `amount: null` (the deal has no value
  recorded; Scalar never sends zero for unknown);
- `currency_unsupported`: the currency is not one Marketer counts (USD, EUR,
  GBP, CAD, AUD); the amount is kept as reported, never converted at a rate
  nobody agreed;
- `amount_not_exact`: a three-decimal currency amount that is not a whole
  number of hundredths.

A not creditable deal is counted as won, explained in the run as "Not
creditable", never credited to a campaign, never summed, and never sent as
a conversion (`not_creditable` is a blocking reason).

The person a deal is about is the contact URN; the contact's name rides in
the link title and is never stored. The deal's card title (which Scalar
writes as "<contact> in <pipeline>") is stored for display, never used for
matching, and erased with the account.

`tests/test_scalar_contract.py` pins all of this to Scalar's publisher:
`tests/fixtures/scalar/deal_events.json` is the output of Scalar's own
`buildEnvelope` and `dealEventData` (`scripts/scalar_deal_events.mts`), and
when a Scalar checkout is present the test regenerates it and fails on any
difference.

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
