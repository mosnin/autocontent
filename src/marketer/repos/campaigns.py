"""Campaigns: the orchestration layer over Studio, Press, and Ads.

All queries user-scoped. Spend attribution: content jobs/articles the
runner spawns carry campaign_id, so `spent_usd` is a single rollup over
spend_ledger through those foreign keys.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from .. import actor, admetos_outbox
from ..config import settings
from ..db import get_pool
from ..models import Campaign, CampaignItem


def _row_to_campaign(row) -> Campaign:
    d = dict(row)
    for k in ("goal", "audience"):
        if isinstance(d.get(k), str):
            d[k] = json.loads(d[k])
    if d.get("channels") is None:
        d.pop("channels", None)
    return Campaign(**d)


def _row_to_item(row) -> CampaignItem:
    d = dict(row)
    if isinstance(d.get("config"), str):
        d["config"] = json.loads(d["config"])
    return CampaignItem(**d)


class CampaignRequestConflict(Exception):
    """The request ID belongs to different input, another actor or a deleted draft."""


def _stamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


async def create(
    *,
    user_id: str,
    name: str,
    objective: str = "",
    budget_usd: Decimal,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    goal: dict | None = None,
    audience: dict | None = None,
    channels: list[str] | None = None,
    request_id: UUID | None = None,
) -> Campaign:
    pool = await get_pool()
    # The campaign and its Admetos event commit together (admetos_outbox).
    async with pool.acquire() as conn, conn.transaction():
        if request_id is not None:
            # Omitted starts_at means "on first commit". Never hash a generated
            # timestamp or mutable campaign state when reconciling an operation.
            payload = [actor.current_id(), name, objective, format(budget_usd, ".2f"),
                       _stamp(starts_at), _stamp(ends_at), goal, audience, channels or []]
            encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True,
                                 allow_nan=False).encode("utf8")
            fingerprint = hashlib.sha256(encoded).hexdigest()
            reserved = await conn.fetchval(
                """
                insert into campaign_requests (user_id, request_id, request_hash)
                values ($1, $2, $3) on conflict (user_id, request_id) do nothing
                returning request_id
                """, user_id, request_id, fingerprint,
            )
            if reserved is None:
                # A concurrent insert waited for the first transaction to settle.
                # In READ COMMITTED this next statement sees its final row.
                prior = await conn.fetchrow(
                    """
                    select c.* from campaigns c join campaign_requests r
                      on c.id = r.campaign_id and c.user_id = r.user_id
                     where r.user_id = $1 and r.request_id = $2 and r.request_hash = $3
                    """, user_id, request_id, fingerprint,
                )
                if prior is None:
                    raise CampaignRequestConflict()
                return _row_to_campaign(prior)
        if goal is None and audience is None and not channels:
            row = await conn.fetchrow(
                """
                insert into campaigns (user_id, name, objective, budget_usd, starts_at, ends_at,
                                       agent_id)
                values ($1, $2, $3, $4, coalesce($5, now()), $6, $7)
                returning *
                """,
                user_id, name, objective, budget_usd, starts_at, ends_at, actor.current_id(),
            )
        else:
            row = await conn.fetchrow(
                """
                insert into campaigns (user_id, name, objective, budget_usd, starts_at, ends_at,
                                       goal, audience, channels, agent_id)
                values ($1, $2, $3, $4, coalesce($5, now()), $6, $7::jsonb, $8::jsonb,
                        coalesce($9::text[], '{}'), $10)
                returning *
                """,
                user_id, name, objective, budget_usd, starts_at, ends_at,
                json.dumps(goal) if goal is not None else None,
                json.dumps(audience) if audience is not None else None, channels,
                actor.current_id(),
            )
        if request_id is not None:
            await conn.execute(
                "update campaign_requests set campaign_id = $3 where user_id = $1 and request_id = $2",
                user_id, request_id, row["id"],
            )
        await admetos_outbox.queue_campaign(conn, row["id"], "campaign.created")
    return _row_to_campaign(row)


async def get(campaign_id: UUID, *, user_id: str) -> Campaign | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "select * from campaigns where id = $1 and user_id = $2",
        campaign_id, user_id,
    )
    return _row_to_campaign(row) if row else None


async def list_for_user(user_id: str, *, request_id: UUID | None = None) -> list[Campaign]:
    pool = await get_pool()
    if request_id is not None:
        row = await pool.fetchrow(
            """
            select c.* from campaigns c join campaign_requests r
              on c.id = r.campaign_id and c.user_id = r.user_id
             where r.user_id = $1 and r.request_id = $2
            """, user_id, request_id,
        )
        return [_row_to_campaign(row)] if row else []
    rows = await pool.fetch(
        "select * from campaigns where user_id = $1 order by created_at desc",
        user_id,
    )
    return [_row_to_campaign(r) for r in rows]


class StaleCampaign(Exception):
    """The reviewed plan is no longer current."""


def launch_revision(campaign: Campaign, items: list[CampaignItem]) -> str:
    """Concurrency token for one campaign and all lanes. It carries no authority."""
    payload = {
        "version": 1,
        "campaign": campaign.model_dump(mode="json"),
        "lanes": [i.model_dump(mode="json") for i in sorted(items, key=lambda item: item.id)],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def set_status(
    campaign_id: UUID, *, user_id: str, status: str, expected_revision: str | None = None
) -> Campaign | None:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow(
            "select * from campaigns where id = $1 and user_id = $2 for update",
            campaign_id, user_id,
        )
        if current is None:
            return None
        before = current["status"]
        if status == "running" and before == "completed":
            raise StaleCampaign()
        if expected_revision is not None:
            # The parent lock also serializes FK inserts. Lock existing lanes in
            # a stable order so edits cannot slip between comparison and commit.
            rows = await conn.fetch(
                "select * from campaign_items where campaign_id = $1 and user_id = $2 "
                "order by id for update", campaign_id, user_id,
            )
            revision = launch_revision(_row_to_campaign(current), [_row_to_item(r) for r in rows])
            if revision != expected_revision or before == "running":
                raise StaleCampaign()
        row = await conn.fetchrow(
            """
            update campaigns set status = $3, updated_at = now()
            where id = $1 and user_id = $2
            returning *
            """,
            campaign_id, user_id, status,
        )
        # Only a real move is news: setting the status it already has is not.
        if row is not None and before != status:
            await admetos_outbox.queue_campaign(conn, row["id"], "campaign.updated")
    return _row_to_campaign(row) if row else None


_UNSET = object()


async def update_plan(
    campaign_id: UUID, *, user_id: str, goal: object = _UNSET, audience: object = _UNSET,
    channels: object = _UNSET,
) -> Campaign | None:
    """Set the goal, audience or channels (each only when passed; None clears
    goal or audience). Plan edits are not status moves, so they publish nothing."""
    sets: list[str] = []
    args: list[object] = [campaign_id, user_id]
    if goal is not _UNSET:
        args.append(json.dumps(goal) if goal is not None else None)
        sets.append(f"goal = ${len(args)}::jsonb")
    if audience is not _UNSET:
        args.append(json.dumps(audience) if audience is not None else None)
        sets.append(f"audience = ${len(args)}::jsonb")
    if channels is not _UNSET:
        args.append(list(channels or []))  # type: ignore[call-overload]
        sets.append(f"channels = ${len(args)}::text[]")
    pool = await get_pool()
    if not sets:
        row = await pool.fetchrow(
            "select * from campaigns where id = $1 and user_id = $2", campaign_id, user_id)
    else:
        row = await pool.fetchrow(
            f"""update campaigns set {", ".join(sets)}, updated_at = now()
                 where id = $1 and user_id = $2 returning *""",
            *args,
        )
    return _row_to_campaign(row) if row else None


async def list_running() -> list[Campaign]:
    """Every running campaign across users — the runner cron's worklist."""
    pool = await get_pool()
    rows = await pool.fetch("select * from campaigns where status = 'running'")
    return [_row_to_campaign(r) for r in rows]


# --------------------------------------------------------------------------- items

async def add_item(
    *,
    campaign_id: UUID,
    user_id: str,
    kind: str,
    ref_id: UUID,
    cadence_per_week: int = 3,
    config: dict | None = None,
) -> CampaignItem:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        insert into campaign_items (campaign_id, user_id, kind, ref_id, cadence_per_week, config)
        values ($1, $2, $3, $4, $5, $6::jsonb)
        on conflict (campaign_id, kind, ref_id) do update
            set cadence_per_week = excluded.cadence_per_week,
                enabled = true
        returning *
        """,
        campaign_id, user_id, kind, ref_id, cadence_per_week,
        json.dumps(config or {}),
    )
    return _row_to_item(row)


async def list_items(campaign_id: UUID, *, user_id: str) -> list[CampaignItem]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select * from campaign_items
        where campaign_id = $1 and user_id = $2
        order by kind, created_at
        """,
        campaign_id, user_id,
    )
    return [_row_to_item(r) for r in rows]


async def set_item_enabled(
    item_id: UUID, *, user_id: str, enabled: bool,
    campaign_id: UUID | None = None,
) -> CampaignItem | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update campaign_items set enabled = $3
        where id = $1 and user_id = $2
          and ($4::uuid is null or campaign_id = $4)
        returning *
        """,
        item_id, user_id, enabled, campaign_id,
    )
    return _row_to_item(row) if row else None


async def remove_item(item_id: UUID, *, user_id: str) -> bool:
    pool = await get_pool()
    result = await pool.execute(
        "delete from campaign_items where id = $1 and user_id = $2",
        item_id, user_id,
    )
    return result.endswith("1")


# --------------------------------------------------------------------------- rollups

# One fragment per figure, so spent_usd, pending_work_count and the budget
# projection can never disagree about what a campaign has spent or holds.
# Each reads $1 = campaign id, $2 = user id.
_LANDED_SQL = """
    select coalesce(sum(sl.cost_usd), 0) from spend_ledger sl
     where sl.user_id = $2
       and (
         sl.job_id in (select id from jobs where campaign_id = $1)
         or sl.article_id in (select id from articles where campaign_id = $1)
         or sl.image_post_id in (select id from image_posts where campaign_id = $1)
         or sl.studio_asset_id in (select id from studio_assets where campaign_id = $1)
       )"""

_PENDING_SQL = """
    select
      (select count(*) from jobs
        where campaign_id = $1 and user_id = $2
          and status not in ('done', 'failed', 'skipped', 'rejected')) +
      (select count(*) from articles
        where campaign_id = $1 and user_id = $2
          and status not in ('done', 'failed')) +
      (select count(*) from image_posts
        where campaign_id = $1 and user_id = $2
          and status not in ('done', 'failed'))"""

# A Studio generation's hold, and when it lapses. A worker claims its asset
# (``studio_assets.claim``, sets started_at) before it spends:
#   unclaimed  the hold lapses STUDIO_UNCLAIMED_TTL_MINUTES after admission;
#              a worker arriving later finds it expired and never spends.
#   claimed    the hold lasts until the asset ends ready or failed. Only a
#              crashed worker's hold lapses, STUDIO_CLAIMED_TTL_MINUTES after
#              it started: the Modal timeout (15 minutes) plus a margin.
# clock_timestamp(), not now(): a statement that waited for the campaign lock
# must judge expiry at the moment it runs, not when its transaction began.
STUDIO_UNCLAIMED_TTL_MINUTES = 30
STUDIO_CLAIMED_TTL_MINUTES = 30

STUDIO_HOLD_LIVE_SQL = f"""(
       (s.started_at is null
        and s.created_at > clock_timestamp() - interval '{STUDIO_UNCLAIMED_TTL_MINUTES} minutes')
    or (s.started_at is not null
        and s.started_at > clock_timestamp() - interval '{STUDIO_CLAIMED_TTL_MINUTES} minutes'))"""

# What the campaign's generating Studio assets still hold, in integer minor
# units: each one's reservation less the spend it has already landed in the
# ledger (that part is in the landed figure).
_STUDIO_HELD_SQL = f"""
    select coalesce(sum(greatest(
             s.reserved_minor - floor(coalesce(
                 (select sum(cost_usd) from spend_ledger
                   where studio_asset_id = s.id and user_id = s.user_id), 0) * 100)::bigint,
             0)), 0)
      from studio_assets s
     where s.campaign_id = $1 and s.user_id = $2
       and s.status = 'generating' and s.reserved_minor > 0
       and {STUDIO_HOLD_LIVE_SQL}"""


async def spent_usd(campaign_id: UUID, *, user_id: str) -> Decimal:
    """Content-credit spend attributed to this campaign (video jobs,
    articles and image posts it spawned, and its Studio assets)."""
    pool = await get_pool()
    return Decimal(await pool.fetchval(_LANDED_SQL, campaign_id, user_id))


@dataclass(frozen=True)
class BudgetProjection:
    """Landed spend, in-flight pieces and Studio holds, read in one statement
    so all three come from one snapshot: a charge landing mid-read can never
    be counted as neither spend nor hold."""

    spent_usd: Decimal
    pending: int
    studio_held_minor: int

    def committed_minor(self, est_per_piece_usd: Decimal) -> int:
        """What the campaign has spent or holds, in integer minor units: landed
        spend, each in-flight piece at the per-piece estimate, and Studio holds."""
        from ..campaign_plan import to_minor

        return (to_minor(self.spent_usd) + to_minor(est_per_piece_usd * self.pending)
                + self.studio_held_minor)


async def budget_projection(campaign_id: UUID, *, user_id: str, conn=None) -> BudgetProjection:
    """The one budget projection: the campaign runner's and the Studio's
    admission. ``conn`` reads inside a caller's transaction (admission holds
    the campaign row lock, which ``spend.record`` also takes before it writes)."""
    db = conn or await get_pool()
    row = await db.fetchrow(
        f"select ({_LANDED_SQL}) as spent, ({_PENDING_SQL}) as pending, "
        f"({_STUDIO_HELD_SQL}) as held",
        campaign_id, user_id,
    )
    return BudgetProjection(spent_usd=Decimal(row["spent"]), pending=int(row["pending"]),
                            studio_held_minor=int(row["held"]))


class BudgetSpent(Exception):
    """The campaign has no room left in its budget for this work. Safe to show."""


class CampaignNotFound(LookupError):
    """The campaign is not this account's."""


def piece_estimate_minor() -> int:
    """The runner's per-piece estimate (a video, article or image post) in
    integer minor units: what an in-flight piece holds against the budget."""
    from ..campaign_plan import to_minor

    return to_minor(Decimal(str(settings.campaign_est_cost_per_piece_usd)))


async def admit(conn, campaign_id: UUID, *, user_id: str, reserve_minor: int) -> None:
    """The one admission for spend-bearing campaign work: the runner's pieces,
    their retries and the Studio's generations all come through here.

    Run it inside ``conn``'s transaction, then insert (or requeue) the work in
    that same transaction: it takes the campaign row lock (the lock
    ``spend.record`` also takes before a charge lands), reads the projection
    in one statement, and refuses with ``BudgetSpent`` unless what the
    campaign has spent and holds plus ``reserve_minor`` fits the budget. The
    lock is held until the caller commits, so two admissions can never both
    spend the same headroom. Dispatch the work only after the commit."""
    from ..campaign_plan import to_minor

    if reserve_minor < 0:
        raise ValueError("a reservation is never negative")
    budget_usd = await conn.fetchval(
        "select budget_usd from campaigns where id = $1 and user_id = $2 for update",
        campaign_id, user_id)
    if budget_usd is None:
        raise CampaignNotFound("campaign not found")
    proj = await budget_projection(campaign_id, user_id=user_id, conn=conn)
    committed = proj.committed_minor(Decimal(str(settings.campaign_est_cost_per_piece_usd)))
    budget = to_minor(Decimal(budget_usd))
    if committed >= budget or committed + reserve_minor > budget:
        raise BudgetSpent("this campaign has spent its budget")


async def work_counts(campaign_id: UUID, *, user_id: str) -> dict:
    """Videos/articles produced under this campaign (total + last 7 days
    per niche, for cadence decisions)."""
    pool = await get_pool()
    videos = await pool.fetch(
        """
        select niche_id, count(*) as total,
               count(*) filter (where created_at > now() - interval '7 days') as last7,
               max(created_at) as last_at
        from jobs
        where campaign_id = $1 and user_id = $2
          and status not in ('failed', 'skipped', 'rejected')
        group by niche_id
        """,
        campaign_id, user_id,
    )
    articles = await pool.fetch(
        """
        select niche_id, count(*) as total,
               count(*) filter (where created_at > now() - interval '7 days') as last7,
               max(created_at) as last_at
        from articles
        where campaign_id = $1 and user_id = $2
          and status <> 'failed'
        group by niche_id
        """,
        campaign_id, user_id,
    )
    images = await pool.fetch(
        """
        select niche_id, count(*) as total,
               count(*) filter (where created_at > now() - interval '7 days') as last7,
               max(created_at) as last_at
        from image_posts
        where campaign_id = $1 and user_id = $2
          and status <> 'failed'
        group by niche_id
        """,
        campaign_id, user_id,
    )
    return {
        "image": {
            r["niche_id"]: {"total": r["total"], "last7": r["last7"], "last_at": r["last_at"]}
            for r in images
        },
        "video": {
            r["niche_id"]: {"total": r["total"], "last7": r["last7"], "last_at": r["last_at"]}
            for r in videos
        },
        "article": {
            r["niche_id"]: {"total": r["total"], "last7": r["last7"], "last_at": r["last_at"]}
            for r in articles
        },
    }


async def pending_work_count(campaign_id: UUID, *, user_id: str) -> int:
    """In-flight (non-terminal) work attributed to the campaign."""
    pool = await get_pool()
    return int(await pool.fetchval(_PENDING_SQL, campaign_id, user_id))
