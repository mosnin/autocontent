-- 0043: Revenue, the revenue-proof product (carried over from Callix).
--
-- Proves which consented campaign touches connect to closed revenue. Five
-- ledgers and one policy row, all user-scoped:
--
--   revenue_consents  append-only consent records per (subject, purpose)
--   revenue_touches   consented contact between a subject and a Marketer
--                     campaign, named by the campaign's Admetos URN
--   revenue_outcomes  append-only deal states as a revenue source reported
--                     them; the newest row per (source, source_ref) is current
--   revenue_runs      descriptive attribution runs with their evidence
--   revenue_conversions  policy decisions on sending a closed deal back to
--                     an ad platform as an offline conversion
--   revenue_audit     append-only log of every policy change and decision
--
-- Money is bigint minor units plus a currency code. Subjects are opaque
-- handles (a person URN or sha256:<hex>); raw emails and phone numbers are
-- refused by the API before they reach any of these tables.

create table if not exists revenue_policies (
    user_id                text primary key references users(id) on delete cascade,
    -- The kill switch: false means no conversion may leave Marketer.
    deliveries_enabled     boolean not null default false,
    require_approval       boolean not null default true,
    require_signed_source  boolean not null default true,
    min_outcomes_for_proof integer not null default 3 check (min_outcomes_for_proof between 1 and 1000),
    attribution_model      text not null default 'last_eligible_touch'
        check (attribution_model in ('last_eligible_touch', 'first_eligible_touch')),
    window_days            integer not null default 30 check (window_days between 1 and 365),
    updated_at             timestamptz not null default now()
);

create table if not exists revenue_consents (
    id              uuid primary key default gen_random_uuid(),
    user_id         text not null references users(id) on delete cascade,
    subject         text not null,
    purpose         text not null check (purpose in ('attribution', 'conversion_feedback')),
    state           text not null check (state in ('granted', 'denied', 'revoked')),
    policy_version  text not null,
    captured_at     timestamptz not null,
    created_at      timestamptz not null default now()
);
create index if not exists revenue_consents_subject_idx
    on revenue_consents (user_id, subject, purpose, captured_at desc);

create table if not exists revenue_touches (
    id               uuid primary key default gen_random_uuid(),
    user_id          text not null references users(id) on delete cascade,
    subject          text not null,
    campaign_urn     text not null,
    channel          text not null check (channel in ('ads', 'press', 'studio', 'campaigns')),
    occurred_at      timestamptz not null,
    fields           jsonb not null default '{}'::jsonb,
    -- What the capture policy did with every field the caller sent.
    field_decisions  jsonb not null default '[]'::jsonb,
    idempotency_key  text not null,
    created_at       timestamptz not null default now(),
    unique (user_id, idempotency_key)
);
create index if not exists revenue_touches_user_idx on revenue_touches (user_id, occurred_at desc);
create index if not exists revenue_touches_campaign_idx on revenue_touches (user_id, campaign_urn);

create table if not exists revenue_outcomes (
    id              uuid primary key default gen_random_uuid(),
    user_id         text not null references users(id) on delete cascade,
    -- 'api' | 'scalar'
    source          text not null,
    -- The source's own id for this report (bus event id, idempotency key).
    event_id        text not null,
    -- The deal's URN in the system that owns it.
    source_ref      text not null,
    subject         text,
    state           text not null check (state in ('open', 'won', 'lost')),
    value_minor     bigint not null check (value_minor >= 0),
    currency        text not null,
    closed_at       timestamptz,
    observed_at     timestamptz not null,
    evidence_level  text not null check (evidence_level in ('signed_source', 'api_reported')),
    raw_sha256      text not null default '',
    created_at      timestamptz not null default now(),
    unique (user_id, source, event_id)
);
create index if not exists revenue_outcomes_ref_idx
    on revenue_outcomes (user_id, source, source_ref, observed_at desc);

create table if not exists revenue_runs (
    id            uuid primary key default gen_random_uuid(),
    user_id       text not null references users(id) on delete cascade,
    version       text not null,
    model         text not null,
    window_days   integer not null,
    as_of         timestamptz not null,
    input_sha256  text not null,
    -- The whole run (rows, per-outcome evidence chains, totals, limitations)
    -- as the engine produced it. Never edited after insert.
    result        jsonb not null,
    created_by    text not null default '',
    created_at    timestamptz not null default now()
);
create index if not exists revenue_runs_user_idx on revenue_runs (user_id, created_at desc);

create table if not exists revenue_conversions (
    id               uuid primary key default gen_random_uuid(),
    user_id          text not null references users(id) on delete cascade,
    outcome_id       uuid not null references revenue_outcomes(id) on delete cascade,
    run_id           uuid references revenue_runs(id) on delete set null,
    destination      text not null check (destination in ('google_ads', 'meta_ads')),
    -- blocked | preview | approved. Approved means a person allowed it; it
    -- does not mean anything was sent (Marketer does not send yet).
    state            text not null check (state in ('blocked', 'preview', 'approved')),
    blocked_reasons  jsonb not null default '[]'::jsonb,
    idempotency_key  text not null,
    payload_preview  jsonb not null default '{}'::jsonb,
    approved_by      text,
    approved_at      timestamptz,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now(),
    unique (user_id, idempotency_key)
);
create index if not exists revenue_conversions_user_idx on revenue_conversions (user_id, created_at desc);

create table if not exists revenue_audit (
    id           bigserial primary key,
    user_id      text not null references users(id) on delete cascade,
    actor        text not null,
    actor_email  text not null default '',
    action       text not null,
    target_type  text not null default '',
    target_id    text not null default '',
    detail       jsonb not null default '{}'::jsonb,
    created_at   timestamptz not null default now()
);
create index if not exists revenue_audit_user_idx on revenue_audit (user_id, created_at desc);
