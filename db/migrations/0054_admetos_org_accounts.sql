-- 0054: An account signed in with Admetos belongs to one org, for good.
--
-- Marketer keeps every record on the account that made it. Until now an
-- Admetos subject had one account, and each sign-in rewrote that account's
-- org to the org of the token. A person in two orgs therefore carried every
-- campaign, asset and ledger row from one org into the other, and the outbox
-- published records made in one org to the other org's bus.
--
--   admetos_identities.org_id   the org the account belongs to. A subject
--                               has one account per org; a sign-in through
--                               another org opens that org's own account.
--                               Backfilled from the account's recorded org,
--                               else the org of its newest session. A row
--                               still null (no org was ever recorded) is
--                               pinned by its next sign-in.
--
--   admetos_sessions            a live session opened through an org other
--                               than its account's is ended.
--
--   users_admetos_org_pinned    refuses any update that moves an account to
--                               a different org. Leaving the org (null) and
--                               coming back to the same one stay allowed.

alter table admetos_identities add column if not exists org_id text;

update admetos_identities i
   set org_id = coalesce(
           (select u.admetos_org_id from users u where u.id = i.user_id),
           (select s.org_id from admetos_sessions s
             where s.user_id = i.user_id and s.org_id is not null
             order by s.created_at desc limit 1))
 where i.org_id is null;

-- A live session opened through an org other than the one its account is
-- now pinned to would keep acting on that account after the person leaves
-- the org it was opened through. End it; the next sign-in through that org
-- opens the org's own account.
update admetos_sessions s
   set revoked_at = now()
  from admetos_identities i
 where i.user_id = s.user_id and i.issuer = s.issuer and i.subject = s.subject
   and s.revoked_at is null
   and s.org_id is not null and i.org_id is not null and s.org_id <> i.org_id;

alter table admetos_identities drop constraint if exists admetos_identities_pkey;

create unique index if not exists admetos_identities_org_key
    on admetos_identities (issuer, subject, org_id) where org_id is not null;
create unique index if not exists admetos_identities_unpinned_key
    on admetos_identities (issuer, subject) where org_id is null;

create or replace function admetos_org_is_pinned() returns trigger as $$
begin
    if new.admetos_org_id is not null
       and new.admetos_org_id is distinct from old.admetos_org_id
       and (old.admetos_org_id is not null
            or exists (select 1 from admetos_identities i
                        where i.user_id = new.id
                          and i.org_id is distinct from new.admetos_org_id))
    then
        raise exception 'account % belongs to another Admetos org', new.id
            using errcode = 'check_violation';
    end if;
    return new;
end;
$$ language plpgsql;

drop trigger if exists users_admetos_org_pinned on users;
create trigger users_admetos_org_pinned
    before update of admetos_org_id on users
    for each row execute function admetos_org_is_pinned();
