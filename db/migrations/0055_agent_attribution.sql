-- 0055: Records what an Admetos agent made.
--
-- An agent's token acts on a person's account, so user_id says whose a row
-- is, never that an agent made it. agent_id is the Govern agent id (agt_...)
-- of the agent whose request created the row; null for a person, a personal
-- access token or a background worker. A spend_ledger row copies it from the
-- piece it charges (marketer.repos.spend), and ad_actions_log names the agent
-- as the actor of what it did.

alter table campaigns         add column if not exists agent_id text;
alter table jobs              add column if not exists agent_id text;
alter table articles          add column if not exists agent_id text;
alter table image_posts       add column if not exists agent_id text;
alter table studio_assets     add column if not exists agent_id text;
alter table ad_campaigns      add column if not exists agent_id text;
alter table ad_actions_log    add column if not exists agent_id text;
alter table spend_ledger      add column if not exists agent_id text;
