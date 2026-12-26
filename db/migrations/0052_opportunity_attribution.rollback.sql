-- Only reverse an unused installation. Retain issued references and review history.
do $$
begin
    lock table revenue_variant_refs in access exclusive mode;
    if exists (select 1 from revenue_variant_refs) then
        raise exception 'Campaign references exist. Preserve attribution history and roll back the application only.';
    end if;
    drop table revenue_opportunity_events;
    drop table revenue_responses;
    drop table revenue_variant_refs;
end $$;
