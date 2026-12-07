-- 0044: Scalar deal events over the Admetos event bus, and deals whose
-- value the source did not report.
--
--   admetos_subscriptions  one row per bus subscription Marketer made for an
--                          org (POST /v1/subscriptions). The signing secret
--                          the bus returns once is kept sealed: AES-256-GCM
--                          under ADMETOS_WEBHOOK_SECRET_KEY, additional data
--                          `<org>/<subscription>`, so a row cannot be moved.
--
--   revenue_outcomes       value_minor and currency become nullable, and
--                          not_creditable_reason says why a deal cannot carry
--                          revenue (Scalar published no amount, a currency
--                          Marketer does not count). Such a deal is still on
--                          the ledger; it is never credited or sent anywhere.
--                          title is the deal's name as its source published
--                          it (the shared model's card title), for display.

create table if not exists admetos_subscriptions (
    org_id          text not null,
    subscription_id text not null,
    filter          text not null,
    endpoint        text not null,
    sealed_secret   text not null,
    created_at      timestamptz not null default now(),
    primary key (org_id, subscription_id)
);

alter table revenue_outcomes
    alter column value_minor drop not null,
    alter column currency drop not null,
    add column if not exists not_creditable_reason text,
    add column if not exists title text;

alter table revenue_outcomes
    add constraint revenue_outcomes_creditable_check
    check (not_creditable_reason is not null or (value_minor is not null and currency is not null));
