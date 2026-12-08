-- 0047: Admetos org and agent lifecycle events consumed from the event bus
-- (marketer.admetos_lifecycle).
--
--   admetos_org_ends     an org that uninstalled Marketer
--                        (installation_removed) or was deleted
--                        (organization_deleted). Its Admetos tokens are
--                        refused while the row exists. A sign-in through the
--                        org deletes an uninstall row; nothing deletes a
--                        deletion.
--
--   admetos_agent_blocks an Admetos agent whose tokens are refused for an
--                        org: revoked (Accounts) and govern_deleted are for
--                        good; govern_status lasts until a newer Govern
--                        status of active. ``at`` is the envelope time of the
--                        event that set it.

create table if not exists admetos_org_ends (
    org_id   text primary key,
    reason   text not null check (reason in ('installation_removed', 'organization_deleted')),
    ended_at timestamptz not null
);

create table if not exists admetos_agent_blocks (
    org_id   text not null,
    agent_id text not null,
    reason   text not null check (reason in ('revoked', 'govern_deleted', 'govern_status')),
    at       timestamptz not null,
    primary key (org_id, agent_id)
);
