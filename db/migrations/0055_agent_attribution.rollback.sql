-- 0055 rollback: drops what each row recorded about the agent that made it.
alter table spend_ledger      drop column if exists agent_id;
alter table ad_actions_log    drop column if exists agent_id;
alter table ad_campaigns      drop column if exists agent_id;
alter table studio_assets     drop column if exists agent_id;
alter table image_posts       drop column if exists agent_id;
alter table articles          drop column if exists agent_id;
alter table jobs              drop column if exists agent_id;
alter table campaigns         drop column if exists agent_id;
