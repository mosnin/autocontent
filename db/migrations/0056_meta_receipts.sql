-- Each remote mutation consumes one decided approval before dispatch.
create table ad_meta_receipts (
    approval_id uuid primary key references ad_approvals(id) on delete cascade,
    user_id text not null references users(id) on delete cascade,
    account_id uuid not null references ad_accounts(id) on delete cascade,
    campaign_id uuid not null references ad_campaigns(id) on delete cascade,
    remote_account text not null,
    remote_campaign text not null,
    status text not null check (status in ('active','paused')),
    budget numeric(14,2) not null check (budget > 0),
    dispatched_at timestamptz not null default now(),
    confirmed_at timestamptz
);
create unique index ad_meta_outstanding on ad_meta_receipts(remote_account)
    where confirmed_at is null;
