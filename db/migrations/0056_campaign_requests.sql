-- One logical creation per account and caller-supplied UUID. A removed
-- campaign leaves a tombstone so a late retry cannot create another draft.
create table if not exists campaign_requests (
    user_id text not null references users(id) on delete cascade,
    request_id uuid not null,
    request_hash text not null,
    campaign_id uuid unique references campaigns(id) on delete set null,
    created_at timestamptz not null default now(),
    primary key (user_id, request_id)
);
