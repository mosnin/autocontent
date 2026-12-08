-- 0048: Admetos membership versions (marketer.admetos_members).
--
--   admetos_membership_marks  the newest membershipVersion Marketer admitted
--                             per (org, person): from member.removed,
--                             member.role_changed, person.erased or a
--                             sign-in token's org claim. No foreign key, so it
--                             outlives the membership and the account. It
--                             only moves forward: an older change is ignored,
--                             and a token older than it signs nothing in.

create table if not exists admetos_membership_marks (
    org_id     text not null,
    subject    text not null,
    version    bigint not null check (version >= 1),
    updated_at timestamptz not null default now(),
    primary key (org_id, subject)
);
