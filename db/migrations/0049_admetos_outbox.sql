-- 0049: Marketer's own events on the Admetos bus (Admetos ADR 0060).
--
--   admetos_outbox  one row per event Marketer publishes: campaign created
--                   and updated, an article or video published. Written in
--                   the same transaction as the change it reports, so a
--                   crash can never commit the change without its event.
--                   The minute cron drains it: each row is claimed under a
--                   lease (claim_id, next_attempt_at), retried on the
--                   contract's schedule, and ends published or as a dead
--                   letter (dropped_at) an operator lists and redrives.
--
-- envelope is the CloudEvents envelope as it is sent, id and idempotency key
-- included, so every attempt sends the same bytes. dedupe_key names the
-- change (type, record, what changed): a second write of the same change is
-- one row. Nothing is written unless the bus is configured and the account
-- is mapped to an Admetos org.

create table if not exists admetos_outbox (
    id              text primary key,
    dedupe_key      text not null unique,
    org_id          text not null,
    user_id         text references users(id) on delete cascade,
    type            text not null,
    subject         text not null,
    envelope        jsonb not null,
    attempts        integer not null default 0 check (attempts >= 0),
    next_attempt_at timestamptz not null default now(),
    claim_id        uuid,
    last_error      text,
    published_at    timestamptz,
    dropped_at      timestamptz,
    redriven_at     timestamptz,
    created_at      timestamptz not null default now()
);

create index if not exists admetos_outbox_due_idx
    on admetos_outbox (next_attempt_at)
    where published_at is null and dropped_at is null;
create index if not exists admetos_outbox_dead_idx
    on admetos_outbox (dropped_at desc) where dropped_at is not null;
