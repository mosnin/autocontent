drop table if exists admetos_logout_tokens;
drop index if exists admetos_sessions_user_idx;
drop index if exists admetos_sessions_sid_idx;
drop table if exists admetos_sessions;
drop table if exists admetos_identities;
alter table users
    drop column if exists admetos_org_role,
    drop column if exists admetos_org_name,
    drop column if exists admetos_org_slug,
    drop column if exists admetos_org_id;
