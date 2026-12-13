-- 0050: the campaign object and the Studio.
--
--   campaigns        gains the three things a campaign was missing to be one
--                    record an agent can run: a measurable goal, an audience
--                    stated as a Graph query (data, executed against the
--                    Admetos Graph only when it is configured) and the
--                    channels it runs on. Budget stays budget_usd (exact
--                    cents in numeric(12,2)); the API reads it out as integer
--                    minor units with its currency.
--
--   studio_assets    one row per generation through the Studio port: an
--                    image, a video, a voice or a piece of copy, with the
--                    prompt, model, provider and cost (integer minor units)
--                    it was made with. The row is written before the
--                    provider is called (status generating) so spend the
--                    provider records is never orphaned, and ends ready or
--                    failed. variant_of names the asset this one is a
--                    variant of; verdict is set only by grading on recorded
--                    numbers. job_id names the posted video whose
--                    post_metrics measure it.
--
--   spend_ledger     gains studio_asset_id, so a Studio generation's spend
--                    rolls up to its campaign like a job's or an article's.

alter table campaigns
    add column if not exists goal     jsonb,
    add column if not exists audience jsonb,
    add column if not exists channels text[] not null default '{}';

create table if not exists studio_assets (
    id           uuid primary key default gen_random_uuid(),
    user_id      text not null references users(id) on delete cascade,
    campaign_id  uuid references campaigns(id) on delete set null,
    variant_of   uuid references studio_assets(id) on delete set null,
    kind         text not null check (kind in ('image', 'video', 'voice', 'copy')),
    provider     text not null,
    model        text not null,
    prompt       text not null,
    -- what else the provider needs: the still a video starts from, a voice.
    params       jsonb not null default '{}'::jsonb,
    status       text not null default 'generating'
                 check (status in ('generating', 'ready', 'failed')),
    error        text,
    cost_minor   bigint not null default 0 check (cost_minor >= 0),
    currency     text not null default 'USD' check (currency ~ '^[A-Z]{3}$'),
    -- media: a path on the artifacts volume; copy: the text itself.
    output_path  text,
    output_text  text,
    job_id       uuid references jobs(id) on delete set null,
    published_at timestamptz,
    verdict      text check (verdict in ('winning', 'losing', 'undecided')),
    graded_at    timestamptz,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);
create index if not exists studio_assets_user_idx
    on studio_assets (user_id, created_at desc);
create index if not exists studio_assets_campaign_idx
    on studio_assets (campaign_id) where campaign_id is not null;
create index if not exists studio_assets_variant_idx
    on studio_assets (variant_of) where variant_of is not null;

alter table spend_ledger
    add column if not exists studio_asset_id uuid references studio_assets(id) on delete set null;
create index if not exists spend_ledger_studio_asset_idx
    on spend_ledger (studio_asset_id) where studio_asset_id is not null;
