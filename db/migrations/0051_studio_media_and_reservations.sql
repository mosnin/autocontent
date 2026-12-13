-- 0051: Studio outputs in the media library, and budget reservations.
--
--   studio_assets.media_asset_id   the media_assets row a ready image, video
--                                  or voice asset was registered as, so its
--                                  bytes download through the library's one
--                                  owner-scoped media route. Null for copy
--                                  (the text is on the row) and for an asset
--                                  whose file could not be indexed.
--
--   studio_assets.reserved_minor   the estimated cost (integer minor units)
--                                  a campaign generation holds against its
--                                  campaign's budget while it is generating.
--                                  Admission takes a lock on the campaign row
--                                  and admits only while landed spend plus
--                                  every open reservation plus this one stays
--                                  within the budget. The worker settles it
--                                  to zero when the asset ends ready or
--                                  failed; its actual cost is then in
--                                  cost_minor and the spend ledger.
--
-- Additive only: nullable or defaulted columns, no rewrite of old rows.

alter table studio_assets
    add column if not exists media_asset_id uuid references media_assets(id) on delete set null,
    add column if not exists reserved_minor bigint not null default 0
        check (reserved_minor >= 0);
create index if not exists studio_assets_open_reservation_idx
    on studio_assets (campaign_id) where status = 'generating' and reserved_minor > 0;

-- started_at: when a worker claimed the asset. A worker claims before it
-- spends, and only while the asset's hold is live; an unclaimed hold lapses
-- 30 minutes after admission, a claimed one only when the asset ends (or 30
-- minutes after a crashed worker started, past the worker's timeout).
alter table studio_assets add column if not exists started_at timestamptz;
