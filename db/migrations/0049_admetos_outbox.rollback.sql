-- 0049 rollback: drops the outbox, and with it any event not yet published.
drop table if exists admetos_outbox;
