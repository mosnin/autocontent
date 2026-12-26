-- Drain and disable retries before applying. Dropping a receipt loses replay protection.
drop table if exists campaign_requests;
