-- 0050 rollback: drops the Studio's assets and the campaign plan columns.
alter table spend_ledger drop column if exists studio_asset_id;
drop table if exists studio_assets;
alter table campaigns
    drop column if exists channels,
    drop column if exists audience,
    drop column if exists goal;
