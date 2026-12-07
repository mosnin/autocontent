alter table revenue_outcomes drop constraint if exists revenue_outcomes_creditable_check;
delete from revenue_outcomes where value_minor is null or currency is null;
alter table revenue_outcomes
    drop column if exists title,
    drop column if exists not_creditable_reason,
    alter column value_minor set not null,
    alter column currency set not null;
drop table if exists admetos_subscriptions;
