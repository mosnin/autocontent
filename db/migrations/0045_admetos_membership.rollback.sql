drop table if exists admetos_member_removals;
drop table if exists admetos_inbound_events;
alter table admetos_sessions drop column if exists org_id;
