-- 0051 rollback: drops the Studio's media link and budget reservations.
drop index if exists studio_assets_open_reservation_idx;
alter table studio_assets
    drop column if exists reserved_minor,
    drop column if exists media_asset_id;
