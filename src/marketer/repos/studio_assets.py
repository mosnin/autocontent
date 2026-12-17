"""Studio assets (migration 0050): one row per generation through the Studio.

Every query is scoped to the owning account (``user_id``): an asset id from
another account reads as not found, and nothing here can attach one
account's asset to another account's campaign, asset or video.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from .. import actor, admetos_outbox
from ..db import get_pool
from . import campaigns as campaigns_repo

COLUMNS = """id, user_id, campaign_id, variant_of, kind, provider, model, prompt, params, status, error,
             cost_minor, currency, output_path, output_text, job_id, published_at, verdict,
             graded_at, media_asset_id, reserved_minor, started_at, created_at, updated_at"""


class LinkRefused(Exception):
    """The asset cannot be linked to that video. Safe to show."""


# Raised by the shared campaign admission (repos.campaigns.admit).
BudgetSpent = campaigns_repo.BudgetSpent


def _row(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    if isinstance(d.get("params"), str):
        d["params"] = json.loads(d["params"])
    return d


async def start(
    *, user_id: str, kind: str, provider: str, model: str, prompt: str,
    campaign_id: UUID | None = None, variant_of: UUID | None = None,
    params: dict[str, Any] | None = None, reserve_minor: int = 0,
) -> dict[str, Any] | None:
    """The row a generation writes before it calls a provider. None when the
    campaign or the base asset is not this account's (or is a different kind).

    A campaign's generation reserves ``reserve_minor`` (its estimated cost,
    integer minor units) against the campaign's budget. Admission locks the
    campaign row, so concurrent generations for one campaign are admitted one
    at a time (``campaigns.admit``, the one admission every spend-bearing
    campaign path uses), and admits only while landed spend, the runner's
    in-flight pieces, every open Studio reservation and this one fit the
    budget; otherwise ``BudgetSpent`` and nothing is written."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        reserved = 0
        if campaign_id is not None:
            try:
                await campaigns_repo.admit(conn, campaign_id, user_id=user_id,
                                           reserve_minor=reserve_minor)
            except campaigns_repo.CampaignNotFound:
                return None
            reserved = reserve_minor
        row = await conn.fetchrow(
            f"""insert into studio_assets
                    (user_id, campaign_id, variant_of, kind, provider, model, prompt, params,
                     reserved_minor, agent_id)
                -- A variant of a variant is a variant of the same base: one family.
                select $1, $2,
                       (select coalesce(variant_of, id) from studio_assets
                         where id = $3 and user_id = $1),
                       $4, $5, $6, $7, $8::jsonb, $9, $10
                 where ($2::uuid is null or exists
                        (select 1 from campaigns where id = $2 and user_id = $1))
                   and ($3::uuid is null or exists
                        (select 1 from studio_assets where id = $3 and user_id = $1 and kind = $4))
                returning {COLUMNS}""",
            user_id, campaign_id, variant_of, kind, provider, model, prompt,
            json.dumps(params or {}), reserved, actor.current_id(),
        )
    return _row(row)


async def claim(asset_id: UUID, *, user_id: str) -> str | None:
    """Claim a generating asset for a worker, before it spends.

    Returns ``"claimed"`` when this worker may generate. A campaign asset is
    claimed under the campaign row lock, and only while its hold is live:
    one whose unclaimed hold has lapsed (someone else may have spent that
    room) is failed as expired here, nothing charged, and ``"expired"`` is
    returned. None when there is nothing to run (not this account's, no longer
    generating, or another worker already claimed it). Once claimed, the hold
    lasts until the asset ends ready or failed."""
    s_live = campaigns_repo.STUDIO_HOLD_LIVE_SQL
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        campaign_id = await conn.fetchval(
            "select campaign_id from studio_assets where id = $1 and user_id = $2",
            asset_id, user_id)
        if campaign_id is not None:
            await conn.execute("select 1 from campaigns where id = $1 for update", campaign_id)
        claimed = await conn.fetchval(
            f"""update studio_assets s set started_at = clock_timestamp(), updated_at = now()
                 where s.id = $1 and s.user_id = $2 and s.status = 'generating'
                   and s.started_at is null
                   and (s.campaign_id is null or {s_live})
                returning s.id""",
            asset_id, user_id)
        if claimed is not None:
            return "claimed"
        expired = await conn.fetchval(
            """update studio_assets
                  set status = 'failed', reserved_minor = 0, cost_minor = 0, updated_at = now(),
                      error = 'expired: its budget hold lapsed before a worker started'
                where id = $1 and user_id = $2 and status = 'generating' and started_at is null
               returning id""",
            asset_id, user_id)
    return "expired" if expired is not None else None


async def finish(
    asset_id: UUID, *, user_id: str, cost_minor: int, output_path: str | None = None,
    output_text: str | None = None, media_asset_id: UUID | None = None,
) -> dict[str, Any] | None:
    """Ready, with its measured cost. The reservation settles: from now on the
    campaign counts the actual cost (in the ledger), not the estimate."""
    pool = await get_pool()
    row = await pool.fetchrow(
        f"""update studio_assets
               set status = 'ready', cost_minor = $3, output_path = $4, output_text = $5,
                   media_asset_id = (select id from media_assets where id = $6 and user_id = $2),
                   reserved_minor = 0, updated_at = now()
             where id = $1 and user_id = $2
            returning {COLUMNS}""",
        asset_id, user_id, cost_minor, output_path, output_text, media_asset_id,
    )
    return _row(row)


async def fail(asset_id: UUID, *, user_id: str, error: str, cost_minor: int) -> None:
    """Failed, with the spend it made. Its reservation is released."""
    pool = await get_pool()
    await pool.execute(
        """update studio_assets set status = 'failed', error = $3, cost_minor = $4,
                  reserved_minor = 0, updated_at = now()
            where id = $1 and user_id = $2""",
        asset_id, user_id, error[:500], cost_minor,
    )


async def get(asset_id: UUID, *, user_id: str) -> dict[str, Any] | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        f"select {COLUMNS} from studio_assets where id = $1 and user_id = $2", asset_id, user_id)
    return _row(row)


async def list_for_user(
    user_id: str, *, campaign_id: UUID | None = None, limit: int = 50,
) -> list[dict[str, Any]]:
    pool = await get_pool()
    rows = await pool.fetch(
        f"""select {COLUMNS} from studio_assets
             where user_id = $1 and ($2::uuid is null or campaign_id = $2)
             order by created_at desc limit $3""",
        user_id, campaign_id, max(1, min(limit, 200)),
    )
    return [_row(r) for r in rows]  # type: ignore[misc]


async def family(asset_id: UUID, *, user_id: str) -> list[dict[str, Any]]:
    """The base asset and its variants, with each one's latest post reading
    (``post_*`` columns, null when it has not been measured)."""
    pool = await get_pool()
    rows = await pool.fetch(
        """select s.id, s.variant_of, s.kind, s.status, s.job_id, s.verdict,
                  pm.impressions as post_impressions, pm.views as post_views,
                  pm.likes as post_likes, pm.comments as post_comments,
                  pm.shares as post_shares, pm.saves as post_saves,
                  pm.sampled_at as post_sampled_at
             from studio_assets s
             left join lateral (
                  select impressions, views, likes, comments, shares, saves, sampled_at
                    from post_metrics
                   where job_id = s.job_id and user_id = s.user_id
                   order by sampled_at desc limit 1) pm on true
            where s.user_id = $2 and (s.id = $1 or s.variant_of = $1)
            order by s.created_at""",
        asset_id, user_id,
    )
    return [dict(r) for r in rows]


async def set_verdicts(user_id: str, verdicts: dict[str, str]) -> None:
    if not verdicts:
        return
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        for asset_id, verdict in verdicts.items():
            await conn.execute(
                """update studio_assets set verdict = $3, graded_at = now(), updated_at = now()
                    where id = $1 and user_id = $2""",
                UUID(asset_id), user_id, verdict,
            )


async def link_post(asset_id: UUID, *, user_id: str, job_id: UUID) -> dict[str, Any] | None:
    """Record that a posted video of this account used the asset. From then
    on that post's metrics are the asset's reading, and the first link
    publishes asset.published. None when the asset is not this account's."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        asset = await conn.fetchrow(
            "select id, status from studio_assets where id = $1 and user_id = $2 for update",
            asset_id, user_id)
        if asset is None:
            return None
        if asset["status"] != "ready":
            raise LinkRefused("only a ready asset can be linked to a post")
        job = await conn.fetchrow(
            """select id, payload->>'provider_post_id' as post_id from jobs
                where id = $1 and user_id = $2""",
            job_id, user_id)
        if job is None:
            raise LinkRefused("no such video on this account")
        if not job["post_id"]:
            raise LinkRefused("that video has not been posted yet")
        row = await conn.fetchrow(
            f"""update studio_assets
                   set job_id = $3, published_at = coalesce(published_at, now()), updated_at = now()
                 where id = $1 and user_id = $2
                returning {COLUMNS}""",
            asset_id, user_id, job_id)
        await admetos_outbox.queue_studio_asset_published(conn, asset_id)
    return _row(row)


async def campaign_creative(campaign_id: UUID, *, user_id: str) -> list[dict[str, Any]]:
    pool = await get_pool()
    rows = await pool.fetch(
        """select id, kind, status, verdict, variant_of from studio_assets
            where campaign_id = $1 and user_id = $2 order by created_at""",
        campaign_id, user_id,
    )
    return [dict(r) for r in rows]


__all__ = ["BudgetSpent", "LinkRefused", "campaign_creative", "claim", "fail", "family", "finish", "get", "link_post",
           "list_for_user", "set_verdicts", "start"]
