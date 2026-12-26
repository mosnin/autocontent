do $$
begin
    lock table revenue_retests, revenue_claim_incidents in access exclusive mode;
    if exists (select 1 from revenue_retests) or exists (select 1 from revenue_claim_incidents) then
        raise exception 'Review records exist. Preserve history and roll back the application only.';
    end if;
    drop table revenue_retests, revenue_claim_incidents;
end $$;
