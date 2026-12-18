-- 0054 rollback: fails while a subject has accounts in more than one org,
-- since the old key allowed one account per subject.
drop trigger if exists users_admetos_org_pinned on users;
drop function if exists admetos_org_is_pinned();
drop index if exists admetos_identities_unpinned_key;
drop index if exists admetos_identities_org_key;
alter table admetos_identities add primary key (issuer, subject);
alter table admetos_identities drop column if exists org_id;
