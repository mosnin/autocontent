-- Human registration fixes a candidate and control before observation starts.
create table revenue_retests (
    user_id text not null references users(id) on delete cascade,
    org_id text not null,
    campaign_id uuid not null references ad_campaigns(id) on delete cascade,
    candidate uuid not null,
    control uuid not null,
    starts_at timestamptz not null,
    registered_at timestamptz not null,
    primary key (user_id, org_id, campaign_id, starts_at),
    foreign key (user_id, candidate) references revenue_variant_refs(user_id, reference) on delete cascade,
    foreign key (user_id, control) references revenue_variant_refs(user_id, reference) on delete cascade,
    check (candidate <> control and starts_at > registered_at)
);

-- Each row is one incident and one pending repair request. No network side effects.
create table revenue_claim_incidents (
    id uuid primary key default gen_random_uuid(),
    user_id text not null,
    reference uuid not null,
    criterion text not null,
    environment text not null,
    failed_build text not null,
    failed_at timestamptz not null,
    verified_build text,
    verified_at timestamptz,
    reviewed_at timestamptz,
    reviewed_by text,
    unique (user_id, reference, criterion, environment, failed_build, failed_at),
    foreign key (user_id, reference) references revenue_variant_refs(user_id, reference) on delete cascade,
    check (verified_at is null or (verified_at > failed_at and verified_build <> failed_build)),
    check (reviewed_at is null or (verified_at is not null and reviewed_at >= verified_at and reviewed_by is not null))
);
create index revenue_open_claims on revenue_claim_incidents(user_id, reference) where reviewed_at is null;
