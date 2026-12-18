"""Image posts (stills + carousels). Payload jsonb carries the plan,
slide paths, and caption; rows are returned as plain dicts."""
from __future__ import annotations

import json
from uuid import UUID

from .. import actor
from ..db import get_pool


def _row(row) -> dict:
    d = dict(row)
    if isinstance(d.get("payload"), str):
        d["payload"] = json.loads(d["payload"])
    return d


async def create(
    *,
    user_id: str,
    niche_id: UUID,
    kind: str = "carousel",
    topic: str = "",
    slide_count: int = 5,
    campaign_id: UUID | None = None,
) -> dict:
    """A new post. A campaign's post is admitted against the budget
    (``campaigns.admit``) and inserted in the same transaction."""
    from . import campaigns as campaigns_repo

    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if campaign_id is not None:
            await campaigns_repo.admit(conn, campaign_id, user_id=user_id,
                                       reserve_minor=campaigns_repo.piece_estimate_minor())
        row = await conn.fetchrow(
            """
            insert into image_posts (user_id, niche_id, campaign_id, kind, topic, payload,
                                     agent_id)
            values ($1, $2, $3, $4, $5, $6::jsonb, $7)
            returning *
            """,
            user_id, niche_id, campaign_id, kind, topic,
            json.dumps({"slide_count": slide_count}), actor.current_id(),
        )
    return _row(row)


async def get(image_post_id: UUID, *, user_id: str) -> dict | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "select * from image_posts where id = $1 and user_id = $2",
        image_post_id, user_id,
    )
    return _row(row) if row else None


async def list_for_user(
    user_id: str, *, status: str | None = None, limit: int = 50
) -> list[dict]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select * from image_posts
        where user_id = $1 and ($2::text is null or status = $2)
        order by created_at desc limit $3
        """,
        user_id, status, limit,
    )
    return [_row(r) for r in rows]


async def set_status(image_post_id: UUID, *, user_id: str, status: str) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update image_posts set status = $3, updated_at = now()
        where id = $1 and user_id = $2 returning *
        """,
        image_post_id, user_id, status,
    )
    return _row(row)


async def save_payload(image_post_id: UUID, *, user_id: str, payload: dict) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update image_posts set payload = $3::jsonb, updated_at = now()
        where id = $1 and user_id = $2 returning *
        """,
        image_post_id, user_id, json.dumps(payload),
    )
    return _row(row)


async def complete(
    image_post_id: UUID, *, user_id: str, provider_post_id: str
) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update image_posts
        set status = 'done', provider_post_id = $3, error = null, updated_at = now()
        where id = $1 and user_id = $2 returning *
        """,
        image_post_id, user_id, provider_post_id,
    )
    return _row(row)


async def fail(image_post_id: UUID, *, user_id: str, error: str) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update image_posts set status = 'failed', error = $3, updated_at = now()
        where id = $1 and user_id = $2 returning *
        """,
        image_post_id, user_id, error,
    )
    return _row(row)


async def claim_for_retry(image_post_id: UUID, *, user_id: str) -> bool:
    """Atomic failed -> queued reset (retry button double-click safety)."""
    from . import campaigns as campaigns_repo

    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        # A campaign's post holds the budget again (``campaigns.admit``).
        campaign_id = await conn.fetchval(
            "select campaign_id from image_posts where id = $1 and user_id = $2 and status = 'failed'",
            image_post_id, user_id)
        if campaign_id is not None:
            await campaigns_repo.admit(conn, campaign_id, user_id=user_id,
                                       reserve_minor=campaigns_repo.piece_estimate_minor())
        row = await conn.fetchrow(
            """
            update image_posts set status = 'queued', error = null, updated_at = now()
            where id = $1 and user_id = $2 and status = 'failed'
            returning id
            """,
            image_post_id, user_id,
        )
    return row is not None


async def claim_for_scheduling(image_post_id: UUID, *, user_id: str) -> bool:
    """Atomic awaiting_approval -> scheduling claim (double-click safety)."""
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update image_posts set status = 'scheduling', updated_at = now()
        where id = $1 and user_id = $2 and status = 'awaiting_approval'
        returning id
        """,
        image_post_id, user_id,
    )
    return row is not None


async def has_active_for_niche(niche_id: UUID) -> bool:
    """True if the niche already has an in-flight or parked image post.

    ``awaiting_approval`` is parking for a human and must block the next
    campaign cadence tick regardless of age — otherwise
    ``approve_before_post`` niches re-generate (and re-spend) every
    window until an operator acts. In-flight statuses also block so two
    Modal runs cannot overlap on the same niche.

    Do not fold ``awaiting_approval`` into ``_REAPABLE_STATUSES`` — the
    reaper must keep treating parked posts as healthy, not stale.
    """
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        select 1 from image_posts
         where niche_id = $1
           and status not in ('done', 'failed')
         limit 1
        """,
        niche_id,
    )
    return row is not None


_REAPABLE_STATUSES = ("queued", "planning", "generating", "scheduling")
_REAP_ERROR = "reaped: no progress (container died or timed out mid-run)"


async def reap_stale(*, older_than_minutes: int = 120) -> int:
    """Fail image posts stuck in a non-terminal status with no progress —
    crashed/timed-out containers strand them there, invisible to the user
    and silently consuming campaign cadence. awaiting_approval is parking,
    not staleness, so it is exempt."""
    pool = await get_pool()
    result = await pool.execute(
        """
        update image_posts
           set status = 'failed', error = $2, updated_at = now()
         where status = any($1::text[])
           and updated_at < now() - make_interval(mins => $3)
        """,
        list(_REAPABLE_STATUSES), _REAP_ERROR, older_than_minutes,
    )
    return int(result.split()[-1])
