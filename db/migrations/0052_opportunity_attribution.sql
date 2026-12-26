-- Additive. One reference per creative snapshot. A receipt can back one deal only.
create table revenue_variant_refs (
    reference uuid primary key default gen_random_uuid(),
    user_id text not null references users(id) on delete cascade,
    org_id text not null,
    campaign_id uuid not null references ad_campaigns(id) on delete cascade,
    creative_id uuid not null references ad_creatives(id) on delete cascade,
    fingerprint text not null,
    label text not null,
    issued_at timestamptz not null default now(),
    unique(user_id, org_id, campaign_id, creative_id, fingerprint),
    unique(user_id, reference)
);

create table revenue_responses (
    user_id text not null,
    receipt uuid not null,
    reference uuid not null,
    contact text not null,
    policy text not null,
    occurred_at timestamptz not null,
    touch_id uuid not null unique references revenue_touches(id) on delete cascade,
    deal text,
    primary key(user_id, receipt),
    unique(user_id, deal),
    foreign key(user_id, reference) references revenue_variant_refs(user_id, reference) on delete cascade
);
create index revenue_responses_period on revenue_responses(user_id, reference, occurred_at);

-- Revision zero records the response event. Reviews are ordered by the producer's revision.
create table revenue_opportunity_events (
    user_id text not null,
    event_id text not null,
    fingerprint text not null,
    receipt uuid not null,
    revision integer not null check(revision >= 0),
    decision text not null check(decision in ('received','pending','qualified','disqualified')),
    objection text,
    qualified_at timestamptz,
    observed_at timestamptz not null,
    created_at timestamptz not null default now(),
    primary key(user_id, event_id),
    unique(user_id, receipt, revision),
    foreign key(user_id, receipt) references revenue_responses(user_id, receipt) on delete cascade,
    check ((decision = 'qualified') = (qualified_at is not null)),
    check ((decision = 'received') = (revision = 0))
);
