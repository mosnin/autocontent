-- 0026: Sign in with Admetos (opt-in OIDC identity provider).
--
-- Inert unless ADMETOS_ISSUER, ADMETOS_CLIENT_ID and ADMETOS_CLIENT_SECRET
-- are set on the backend. Nothing here changes how Clerk users sign in.
--
--   admetos_identities     one Admetos subject per Marketer user
--   admetos_sessions       opaque, revocable web sessions (sha256 at rest)
--   admetos_logout_tokens  back-channel logout jti replay guard
--
-- Marketer has no team/workspace concept, so the token's single `org`
-- claim is recorded on the user and refreshed on every sign-in. It never
-- touches users.role (platform admin), which stays DB-assigned only.

alter table users
    add column if not exists admetos_org_id   text,
    add column if not exists admetos_org_slug text,
    add column if not exists admetos_org_name text,
    add column if not exists admetos_org_role text;

create table if not exists admetos_identities (
    issuer      text not null,
    subject     text not null,
    user_id     text not null unique references users(id) on delete cascade,
    linked_at   timestamptz not null default now(),
    primary key (issuer, subject)
);

create table if not exists admetos_sessions (
    id          uuid primary key default gen_random_uuid(),
    user_id     text not null references users(id) on delete cascade,
    issuer      text not null,
    subject     text not null,
    sid         text,
    token_hash  text not null unique,
    created_at  timestamptz not null default now(),
    expires_at  timestamptz not null,
    revoked_at  timestamptz
);

create index if not exists admetos_sessions_sid_idx
    on admetos_sessions (issuer, sid) where revoked_at is null;
create index if not exists admetos_sessions_user_idx
    on admetos_sessions (user_id) where revoked_at is null;

create table if not exists admetos_logout_tokens (
    issuer      text not null,
    jti         text not null,
    expires_at  timestamptz not null,
    primary key (issuer, jti)
);
