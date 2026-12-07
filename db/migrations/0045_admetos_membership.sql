-- 0045: Admetos membership changes (com.admetos.accounts.member.removed and
-- member.role_changed) consumed from the event bus.
--
--   admetos_sessions.org_id    the org the sign-in that opened a session
--                              carried, so a removal from one org ends only
--                              the sessions opened in it. Null for sessions
--                              opened before this migration.
--
--   admetos_inbound_events     every bus event applied, keyed (org, event id):
--                              a redelivery is a no-op.
--
--   admetos_member_removals    the latest removal of a person from an org.
--                              An access token for that person and org issued
--                              at or before removed_at is refused; a token
--                              issued later means Admetos let them back in.

alter table admetos_sessions add column if not exists org_id text;

create table if not exists admetos_inbound_events (
    org_id      text not null,
    event_id    text not null,
    type        text not null,
    received_at timestamptz not null default now(),
    primary key (org_id, event_id)
);

create table if not exists admetos_member_removals (
    org_id     text not null,
    subject    text not null,
    removed_at timestamptz not null,
    primary key (org_id, subject)
);
