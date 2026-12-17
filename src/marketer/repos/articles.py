from __future__ import annotations

import json
from uuid import UUID

from ..articles.models import Article, ArticleStatus
from .. import actor
from ..db import get_pool

_COLS = (
    "id, user_id, niche_id, status, topic, focus_keyword, title, slug, "
    "meta_description, keywords, article_markdown, schema_json, "
    "hero_image_path, hero_image_alt, quality, link_suggestions, "
    "word_count, error, created_at, updated_at"
)


def _row_to_model(row) -> Article:
    d = dict(row)
    for key in ("quality", "link_suggestions"):
        if isinstance(d.get(key), str):
            d[key] = json.loads(d[key])
    if d.get("quality") is None:
        d.pop("quality", None)
    d["schema_jsonld"] = d.pop("schema_json", None)
    d["keywords"] = list(d.get("keywords") or [])
    d["link_suggestions"] = d.get("link_suggestions") or []
    return Article.model_validate(d)


async def create(
    *, user_id: str, niche_id: UUID, topic: str = "", campaign_id: UUID | None = None
) -> Article:
    """A new article. A campaign's article is admitted against the budget
    (``campaigns.admit``) and inserted in the same transaction."""
    from . import campaigns as campaigns_repo

    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if campaign_id is not None:
            await campaigns_repo.admit(conn, campaign_id, user_id=user_id,
                                       reserve_minor=campaigns_repo.piece_estimate_minor())
        row = await conn.fetchrow(
            f"""
            insert into articles (user_id, niche_id, topic, campaign_id, agent_id)
            values ($1, $2, $3, $4, $5)
            returning {_COLS}
            """,
            user_id, niche_id, topic, campaign_id, actor.current_id(),
        )
    return _row_to_model(row)


async def save(article: Article) -> None:
    """Persist the in-memory Article after each pipeline stage."""
    pool = await get_pool()
    await pool.execute(
        """
        update articles
           set status = $2,
               topic = $3,
               focus_keyword = $4,
               title = $5,
               -- A slug that has ever been public is frozen (see
               -- db/migrations/0037 and cms.publish.guard_slug_change).
               -- Rewriting it here would move a live URL and would trip
               -- articles_user_public_slug_uniq, failing the run mid-flight.
               slug = case
                          when publication_state = 'draft' and published_at is null
                          then $6
                          else slug
                      end,
               meta_description = $7,
               keywords = $8,
               article_markdown = $9,
               schema_json = $10,
               hero_image_path = $11,
               hero_image_alt = $12,
               quality = $13::jsonb,
               link_suggestions = $14::jsonb,
               word_count = $15,
               error = $16
         where id = $1
        """,
        article.id,
        article.status.value,
        article.topic,
        article.focus_keyword,
        article.title,
        article.slug,
        article.meta_description,
        article.keywords,
        article.article_markdown,
        article.schema_jsonld,
        article.hero_image_path,
        article.hero_image_alt,
        article.quality.model_dump_json() if article.quality else None,
        json.dumps([s.model_dump() for s in article.link_suggestions]),
        article.word_count,
        article.error,
    )


async def get(article_id: UUID, *, user_id: str) -> Article | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        f"select {_COLS} from articles where id = $1 and user_id = $2",
        article_id, user_id,
    )
    return _row_to_model(row) if row else None


async def claim_for_retry(article_id: UUID, *, user_id: str) -> Article | None:
    """Atomic failed->queued retry claim (mirrors jobs.reset_for_retry).

    The `and status = 'failed'` predicate is re-evaluated under a row lock at
    UPDATE time, so of two concurrent retries of the same article (double
    click, or one from the article page and one from the Failures inbox)
    exactly one matches a row; the other gets None. Without this, both could
    pass a read-then-write status check and both spawn run_article_pipeline —
    double generation spend on one article."""
    from . import campaigns as campaigns_repo

    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        # A campaign's article holds the budget again (``campaigns.admit``).
        campaign_id = await conn.fetchval(
            "select campaign_id from articles where id = $1 and user_id = $2 and status = 'failed'",
            article_id, user_id)
        if campaign_id is not None:
            await campaigns_repo.admit(conn, campaign_id, user_id=user_id,
                                       reserve_minor=campaigns_repo.piece_estimate_minor())
        row = await conn.fetchrow(
            f"""
            update articles
               set status = 'queued'::article_status, error = null, updated_at = now()
             where id = $1 and user_id = $2 and status = 'failed'
            returning {_COLS}
            """,
            article_id, user_id,
        )
    return _row_to_model(row) if row else None


async def list_for_user(
    user_id: str,
    *,
    status: ArticleStatus | None = None,
    niche_id: UUID | None = None,
    limit: int = 50,
) -> list[Article]:
    pool = await get_pool()
    rows = await pool.fetch(
        f"""
        select {_COLS} from articles
         where user_id = $1
           and ($2::article_status is null or status = $2)
           and ($3::uuid is null or niche_id = $3)
         order by created_at desc
         limit $4
        """,
        user_id,
        status.value if status is not None else None,
        niche_id,
        limit,
    )
    out: list[Article] = []
    for r in rows:
        try:
            out.append(_row_to_model(r))
        except Exception:  # noqa: BLE001 — one corrupt row must not 500 the list
            import logging

            logging.getLogger(__name__).exception("unparseable article row; skipping")
    return out


async def interlink_candidates(user_id: str, *, limit: int = 25) -> list[dict]:
    """Prior finished articles (title + slug) for internal-link suggestions."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select title, slug from articles
         where user_id = $1 and status = 'done'
           and title is not null and slug is not null
         -- Prefer live articles: a link to an unpublished draft's slug is a
         -- 404 in the finished piece. Ranked, not filtered, so a user who
         -- has published nothing still gets suggestions.
         order by (publication_state = 'published') desc, created_at desc
         limit $2
        """,
        user_id, limit,
    )
    return [{"title": r["title"], "slug": r["slug"]} for r in rows]


async def recent_titles_for_niche(niche_id: UUID, *, user_id: str, limit: int = 25) -> list[str]:
    """Titles/topics of recent articles in the niche (topic dedup input)."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select coalesce(title, topic) as t from articles
         where niche_id = $1 and user_id = $2 and status != 'failed'
         order by created_at desc
         limit $3
        """,
        niche_id, user_id, limit,
    )
    return [r["t"] for r in rows if r["t"]]


async def has_active_for_niche(niche_id: UUID) -> bool:
    """True if the niche already has a non-terminal article.

    Campaign ticks must not spawn a second article while one is still
    researching/writing/imaging — there is no approval park, but a
    high cadence plus a slow or stuck run would otherwise double-spend.
    """
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        select 1 from articles
         where niche_id = $1
           and status not in ('done', 'failed')
         limit 1
        """,
        niche_id,
    )
    return row is not None


async def reap_stale(*, older_than_minutes: int = 120) -> int:
    """Fail articles stuck in a non-terminal status with no progress —
    same contract as jobs.reap_stale."""
    pool = await get_pool()
    result = await pool.execute(
        """
        update articles
           set status = 'failed',
               error = 'reaped: no progress (container died or timed out mid-run)'
         where status not in ('done', 'failed')
           and updated_at < now() - make_interval(mins => $1)
        """,
        older_than_minutes,
    )
    return int(result.split()[-1])


async def cost_usd(article_id: UUID, *, user_id: str):
    """Total ledger spend attributed to one article."""
    from decimal import Decimal

    pool = await get_pool()
    val = await pool.fetchval(
        """
        select coalesce(sum(cost_usd), 0) from spend_ledger
         where article_id = $1 and user_id = $2
        """,
        article_id, user_id,
    )
    return Decimal(val) if val is not None else Decimal(0)
