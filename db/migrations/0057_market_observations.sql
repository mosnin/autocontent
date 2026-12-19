-- No raw upstream payload, customer contacts or credentials.
create table market_observations (
  user_id text not null references users(id) on delete cascade,
  request_id uuid not null,
  campaign_id uuid references ad_campaigns(id) on delete cascade,
  domain text not null,
  source text not null,
  call_id text not null,
  cost_micros bigint check (cost_micros >= 0),
  profile jsonb not null,
  observed_at timestamptz not null default now(),
  primary key (user_id,request_id)
);
create index market_by_domain on market_observations(user_id,domain,campaign_id,observed_at desc);
