-- 0051 rollback: drops the Studio's media link, budget reservations and worker claims.
drop index if exists studio_assets_open_reservation_idx;
alter table studio_assets
    drop column if exists started_at,
    drop column if exists reserved_minor,
    drop column if exists media_asset_id;
