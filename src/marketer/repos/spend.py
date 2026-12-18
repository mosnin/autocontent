from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from .. import actor
from ..db import get_pool
from ..models import SpendEntry, SpendHistoryRow


# The campaign a charge belongs to, through whichever piece it is for.
_CAMPAIGN_LOCK_SQL = """
    select id from campaigns
     where id = coalesce(
             (select campaign_id from studio_assets where id = $1),
             (select campaign_id from jobs where id = $2),
             (select campaign_id from articles where id = $3),
             (select campaign_id from image_posts where id = $4))
     for update"""


# The agent a charge is for: the one whose request made the piece it pays
# for (migration 0055), else the agent acting in this request, if any.
_AGENT_SQL = """coalesce(
        (select agent_id from studio_assets where id = $6::uuid),
        (select agent_id from jobs where id = $3::uuid),
        (select agent_id from articles where id = $4::uuid),
        (select agent_id from image_posts where id = $5::uuid),
        $11::text)"""


async def record(entry: SpendEntry) -> None:
    """Write one charge. A charge for a campaign's piece first takes the
    campaign row's lock, the same lock the Studio's budget admission holds,
    so a charge and an admission are serialized: admission never reads a
    snapshot taken while a charge is half landed. The charge names the agent
    that made the piece, so an agent's spend is attributed to it."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if any((entry.studio_asset_id, entry.job_id, entry.article_id, entry.image_post_id)):
            await conn.execute(_CAMPAIGN_LOCK_SQL, entry.studio_asset_id, entry.job_id,
                               entry.article_id, entry.image_post_id)
        if entry.studio_asset_id is not None:
            # A Studio generation (migration 0050). Kept a separate statement so
            # every other spend path writes exactly the columns it always has.
            await conn.execute(
                f"""
                insert into spend_ledger
                    (user_id, niche_id, job_id, article_id, image_post_id, studio_asset_id,
                     provider, sku, units, cost_usd, agent_id)
                values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, {_AGENT_SQL})
                """,
                entry.user_id, entry.niche_id, entry.job_id, entry.article_id,
                entry.image_post_id, entry.studio_asset_id,
                entry.provider, entry.sku, entry.units, entry.cost_usd, actor.current_id(),
            )
            return
        await conn.execute(
            f"""
            insert into spend_ledger
                (user_id, niche_id, job_id, article_id, image_post_id, provider, sku, units,
                 cost_usd, agent_id)
            values ($1, $2, $3, $4, $5, $7, $8, $9, $10, {_AGENT_SQL})
            """,
            entry.user_id, entry.niche_id, entry.job_id, entry.article_id,
            entry.image_post_id, None,
            entry.provider, entry.sku, entry.units, entry.cost_usd, actor.current_id(),
        )


async def today_spend_usd(*, user_id: str, niche_id: UUID) -> Decimal:
    """Sum today's USD spend for a (user, niche). Cap check reads this."""
    pool = await get_pool()
    val = await pool.fetchval(
        """
        select coalesce(sum(cost_usd), 0)::numeric
          from spend_ledger
         where user_id = $1
           and niche_id = $2
           and created_at::date = (now() at time zone 'utc')::date
        """,
        user_id, niche_id,
    )
    return Decimal(val)


async def today_spend_total_usd(*, user_id: str) -> Decimal:
    """Sum today's USD spend for a user across ALL niches. Global-cap check reads this."""
    pool = await get_pool()
    val = await pool.fetchval(
        """
        select coalesce(sum(cost_usd), 0)::numeric
          from spend_ledger
         where user_id = $1
           and created_at::date = (now() at time zone 'utc')::date
        """,
        user_id,
    )
    return Decimal(val)


async def today_spend_by_niche(*, user_id: str) -> dict[UUID, Decimal]:
    """One row per niche the user has spent on today. Powers the dashboard."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select niche_id, coalesce(sum(cost_usd), 0)::numeric as total
          from spend_ledger
         where user_id = $1
           and created_at::date = (now() at time zone 'utc')::date
         group by niche_id
        """,
        user_id,
    )
    return {r["niche_id"]: Decimal(r["total"]) for r in rows}


async def history(
    *,
    user_id: str,
    days: int,
    niche_id: UUID | None = None,
) -> list[SpendHistoryRow]:
    """Return per-day per-niche spend aggregates for the last ``days`` days.

    The bucketing is UTC calendar day, matching the ``created_at`` timezone
    used throughout the rest of the spend queries. ``niche_id=None`` returns
    all niches for the user.
    """
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select date_trunc('day', created_at)::date as day,
               niche_id,
               sum(cost_usd) as cost_usd
          from spend_ledger
         where user_id = $1
           and created_at >= now() - ($2 || ' days')::interval
           and ($3::uuid is null or niche_id = $3)
         group by 1, 2
         order by 1 asc, 2 asc
        """,
        user_id,
        str(days),
        niche_id,
    )
    return [
        SpendHistoryRow(
            day=r["day"],
            niche_id=r["niche_id"],
            cost_usd=Decimal(r["cost_usd"]),
        )
        for r in rows
    ]


async def cost_by_job(job_ids: list[UUID], *, user_id: str) -> dict[UUID, Decimal]:
    """Sum spend_ledger.cost_usd grouped by job_id for the given set.

    Returns a dict keyed by job_id. Missing job_ids (no spend rows) map to
    ``Decimal('0')``. Uses a single query — no N+1.
    """
    if not job_ids:
        return {}
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select job_id, coalesce(sum(cost_usd), 0)::numeric as total
          from spend_ledger
         where job_id = any($1::uuid[])
           and user_id = $2
         group by job_id
        """,
        [str(jid) for jid in job_ids],
        user_id,
    )
    result: dict[UUID, Decimal] = {jid: Decimal("0") for jid in job_ids}
    for r in rows:
        result[r["job_id"]] = Decimal(r["total"])
    return result


class SpendCapExceeded(Exception):
    """Raised when a spend cap is exceeded.

    ``scope`` distinguishes per-niche caps (``"niche"``) from the
    user-level global cap (``"global"``). Defaults to ``"niche"`` for
    backward compatibility with callers that don't pass the kwarg.
    """

    def __init__(
        self, message: str = "", *, scope: str = "niche", after_spend: bool = False
    ) -> None:
        super().__init__(message)
        self.scope = scope
        # True when the breach was detected AFTER a real charge was already
        # recorded (SpendContext.log's post-write re-check), vs. a pre-flight
        # ensure_can_spend breach where nothing was spent. Lets callers that
        # would otherwise fall back on a pre-flight breach (e.g. generated
        # music -> free library) correctly FAIL the job on a real breach
        # instead of discarding an already-billed artifact.
        self.after_spend = after_spend


async def assert_within_cap(*, user_id: str, niche_id: UUID, cap_usd: Decimal) -> None:
    spent = await today_spend_usd(user_id=user_id, niche_id=niche_id)
    if spent >= cap_usd:
        raise SpendCapExceeded(
            f"niche {niche_id} hit daily cap: ${spent} >= ${cap_usd}",
            scope="niche",
        )
