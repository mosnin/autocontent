"""Revenue ledgers (migration 0043). Every query is user-scoped.

Consents, outcomes, runs and audit rows are append-only: inserted and read,
never updated or deleted. Touches are insert-once per idempotency key. The
only rows that change are the user's policy and a conversion's approval.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from ..db import get_pool
from ..revenue.contracts import Consent, Outcome, Policy, Touch, parse_urn

# Hard ceilings on what one run reads. A run over more than this is a
# warehouse job, not a request, and says so rather than silently truncating.
MAX_LEDGER_ROWS = 50_000


class RevenuePolicy(BaseModel):
    deliveries_enabled: bool = False
    require_approval: bool = True
    require_signed_source: bool = True
    min_outcomes_for_proof: int = 3
    attribution_model: str = "last_eligible_touch"
    window_days: int = 30
    updated_at: datetime | None = None

    def engine(self) -> Policy:
        return Policy(
            deliveries_enabled=self.deliveries_enabled,
            require_approval=self.require_approval,
            require_signed_source=self.require_signed_source,
            min_outcomes_for_proof=self.min_outcomes_for_proof,
            model=self.attribution_model,  # type: ignore[arg-type]
            window_days=self.window_days,
        )


class ConsentRow(BaseModel):
    id: UUID
    subject: str
    purpose: str
    state: str
    policy_version: str
    captured_at: datetime
    created_at: datetime


class TouchRow(BaseModel):
    id: UUID
    subject: str
    campaign_urn: str
    channel: str
    occurred_at: datetime
    fields: dict[str, Any] = Field(default_factory=dict)
    field_decisions: list[dict[str, Any]] = Field(default_factory=list)
    idempotency_key: str
    created_at: datetime


class OutcomeRow(BaseModel):
    id: UUID
    source: str
    event_id: str
    source_ref: str
    subject: str | None
    state: str
    value_minor: int | None
    currency: str | None
    closed_at: datetime | None
    observed_at: datetime
    evidence_level: str
    created_at: datetime
    # Why the deal cannot carry revenue (no_amount, currency_unsupported,
    # amount_not_exact); None when it can.
    not_creditable_reason: str | None = None
    # The deal's name as its source published it.
    title: str | None = None


class RunSummary(BaseModel):
    id: UUID
    version: str
    model: str
    window_days: int
    as_of: datetime
    input_sha256: str
    totals: dict[str, int] = Field(default_factory=dict)
    revenue: dict[str, dict[str, int]] = Field(default_factory=dict)
    created_by: str
    created_at: datetime


class RunRow(RunSummary):
    result: dict[str, Any]


class ConversionRow(BaseModel):
    id: UUID
    outcome_id: UUID
    run_id: UUID | None
    destination: str
    state: str
    blocked_reasons: list[str] = Field(default_factory=list)
    idempotency_key: str
    payload_preview: dict[str, Any] = Field(default_factory=dict)
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # The deal's title from its source card, for display. Listing only.
    outcome_title: str | None = None


class AuditRow(BaseModel):
    id: int
    actor: str
    actor_email: str
    action: str
    target_type: str
    target_id: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


def _json(d: dict, *keys: str) -> dict:
    for k in keys:
        v = d.get(k)
        if isinstance(v, str):
            d[k] = json.loads(v)
    return d


# ------------------------------------------------------------------ policy


async def get_policy(user_id: str, *, connection=None) -> RevenuePolicy:
    pool = connection if connection is not None else await get_pool()
    row = await pool.fetchrow("select * from revenue_policies where user_id = $1", user_id)
    if row is None:
        return RevenuePolicy()
    d = dict(row)
    d.pop("user_id", None)
    return RevenuePolicy(**d)


async def set_policy(user_id: str, **changes: Any) -> RevenuePolicy:
    current = (await get_policy(user_id)).model_dump()
    current.update({k: v for k, v in changes.items() if k in current and k != "updated_at"})
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        insert into revenue_policies (user_id, deliveries_enabled, require_approval,
            require_signed_source, min_outcomes_for_proof, attribution_model, window_days)
        values ($1, $2, $3, $4, $5, $6, $7)
        on conflict (user_id) do update set
            deliveries_enabled = excluded.deliveries_enabled,
            require_approval = excluded.require_approval,
            require_signed_source = excluded.require_signed_source,
            min_outcomes_for_proof = excluded.min_outcomes_for_proof,
            attribution_model = excluded.attribution_model,
            window_days = excluded.window_days,
            updated_at = now()
        returning *
        """,
        user_id, current["deliveries_enabled"], current["require_approval"],
        current["require_signed_source"], current["min_outcomes_for_proof"],
        current["attribution_model"], current["window_days"],
    )
    d = dict(row)
    d.pop("user_id", None)
    return RevenuePolicy(**d)


# ---------------------------------------------------------------- consents


async def add_consent(
    *, user_id: str, subject: str, purpose: str, state: str,
    policy_version: str, captured_at: datetime,
) -> ConsentRow:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        insert into revenue_consents (user_id, subject, purpose, state, policy_version, captured_at)
        values ($1, $2, $3, $4, $5, $6)
        returning id, subject, purpose, state, policy_version, captured_at, created_at
        """,
        user_id, subject, purpose, state, policy_version, captured_at,
    )
    return ConsentRow(**dict(row))


async def list_consents(user_id: str, *, subject: str | None = None, limit: int = 200) -> list[ConsentRow]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select id, subject, purpose, state, policy_version, captured_at, created_at
        from revenue_consents
        where user_id = $1 and ($2::text is null or subject = $2)
        order by captured_at desc, id desc limit $3
        """,
        user_id, subject, limit,
    )
    return [ConsentRow(**dict(r)) for r in rows]


async def consent_in_force(user_id: str, subject: str, purpose: str, at: datetime) -> Consent | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        select id, subject, purpose, state, policy_version, captured_at
        from revenue_consents
        where user_id = $1 and subject = $2 and purpose = $3 and captured_at <= $4
        order by captured_at desc, (state <> 'granted') desc, id desc limit 1
        """,
        user_id, subject, purpose, at,
    )
    if row is None:
        return None
    return Consent(id=str(row["id"]), subject=row["subject"], purpose=row["purpose"],
                   state=row["state"], captured_at=row["captured_at"],
                   policy_version=row["policy_version"])


# ----------------------------------------------------------------- touches


async def add_touch(
    *, user_id: str, subject: str, campaign_urn: str, channel: str,
    occurred_at: datetime, fields: dict, field_decisions: list[dict], idempotency_key: str,
) -> tuple[TouchRow, bool]:
    """Insert once per idempotency key. Returns (row, created)."""
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        insert into revenue_touches (user_id, subject, campaign_urn, channel, occurred_at,
            fields, field_decisions, idempotency_key)
        values ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8)
        on conflict (user_id, idempotency_key) do nothing
        returning *
        """,
        user_id, subject, campaign_urn, channel, occurred_at,
        json.dumps(fields), json.dumps(field_decisions), idempotency_key,
    )
    created = row is not None
    if row is None:
        row = await pool.fetchrow(
            "select * from revenue_touches where user_id = $1 and idempotency_key = $2",
            user_id, idempotency_key,
        )
    d = _json(dict(row), "fields", "field_decisions")
    d.pop("user_id", None)
    return TouchRow(**d), created


async def list_touches(
    user_id: str, *, campaign_urn: str | None = None, limit: int = 200
) -> list[TouchRow]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select * from revenue_touches
        where user_id = $1 and ($2::text is null or campaign_urn = $2)
        order by occurred_at desc, id desc limit $3
        """,
        user_id, campaign_urn, limit,
    )
    out = []
    for r in rows:
        d = _json(dict(r), "fields", "field_decisions")
        d.pop("user_id", None)
        out.append(TouchRow(**d))
    return out


# ---------------------------------------------------------------- outcomes


async def add_outcome(
    *, user_id: str, source: str, event_id: str, source_ref: str, subject: str | None,
    state: str, value_minor: int | None, currency: str | None, closed_at: datetime | None,
    observed_at: datetime, evidence_level: str, raw_sha256: str = "",
    not_creditable_reason: str | None = None, title: str | None = None,
) -> tuple[OutcomeRow, bool]:
    """Append one report. A redelivered event (same source + event id) is a
    no-op that returns the original row."""
    pool = await get_pool()
    cols = ("id, source, event_id, source_ref, subject, state, value_minor, currency, "
            "closed_at, observed_at, evidence_level, created_at, not_creditable_reason, title")
    row = await pool.fetchrow(
        f"""
        insert into revenue_outcomes (user_id, source, event_id, source_ref, subject, state,
            value_minor, currency, closed_at, observed_at, evidence_level, raw_sha256,
            not_creditable_reason, title)
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        on conflict (user_id, source, event_id) do nothing
        returning {cols}
        """,
        user_id, source, event_id, source_ref, subject, state, value_minor, currency,
        closed_at, observed_at, evidence_level, raw_sha256, not_creditable_reason, title,
    )
    created = row is not None
    if row is None:
        row = await pool.fetchrow(
            f"select {cols} from revenue_outcomes where user_id = $1 and source = $2 and event_id = $3",
            user_id, source, event_id,
        )
    return OutcomeRow(**dict(row)), created


async def list_outcomes(user_id: str, *, limit: int = 200) -> list[OutcomeRow]:
    """The current state of each deal (newest report per source_ref)."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        with ranked as (
            select *,
                row_number() over (partition by source, source_ref order by observed_at desc, id desc) as rn,
                source = 'scalar' and count(*) over (
                    partition by source, source_ref, observed_at) > 1 as conflicted
            from revenue_outcomes where user_id = $1
        )
        select id, source, event_id, source_ref, subject,
            case when conflicted then 'open' else state end as state,
            case when not conflicted then value_minor end as value_minor,
            case when not conflicted then currency end as currency,
            case when not conflicted then closed_at end as closed_at,
            observed_at, evidence_level, created_at,
            case when conflicted then 'conflicting_revision' else not_creditable_reason end as not_creditable_reason,
            title
        from ranked where rn = 1 order by observed_at desc, id desc limit $2
        """,
        user_id, limit,
    )
    return [OutcomeRow(**dict(r)) for r in rows]


async def get_outcome(outcome_id: UUID, *, user_id: str) -> OutcomeRow | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        select id, source, event_id, source_ref, subject, state, value_minor, currency,
            closed_at, observed_at, evidence_level, created_at, not_creditable_reason, title
        from revenue_outcomes where id = $1 and user_id = $2
        """,
        outcome_id, user_id,
    )
    return OutcomeRow(**dict(row)) if row else None


# --------------------------------------------------- ledgers for the engine


async def load_ledgers(user_id: str, *, as_of: datetime | None = None) -> tuple[list[Touch], list[Outcome], list[Consent], bool]:
    """Everything one run reads, as engine records. The bool is True when a
    ledger hit MAX_LEDGER_ROWS (the run then refuses rather than lies)."""
    pool = await get_pool()
    limit = MAX_LEDGER_ROWS + 1
    t_rows = await pool.fetch(
        "select id, subject, campaign_urn, channel, occurred_at from revenue_touches "
        "where user_id = $1 and ($3::timestamptz is null or (created_at <= $3 and occurred_at <= $3)) "
        "order by occurred_at desc limit $2", user_id, limit, as_of)
    o_rows = await pool.fetch(
        "select id, source, source_ref, subject, state, value_minor, currency, closed_at, "
        "observed_at, evidence_level, not_creditable_reason from revenue_outcomes where user_id = $1 "
        "and ($3::timestamptz is null or (created_at <= $3 and observed_at <= $3)) "
        "order by observed_at desc limit $2", user_id, limit, as_of)
    c_rows = await pool.fetch(
        "select id, subject, purpose, state, policy_version, captured_at from revenue_consents "
        "where user_id = $1 and ($3::timestamptz is null or (created_at <= $3 and captured_at <= $3)) "
        "order by captured_at desc limit $2", user_id, limit, as_of)
    return _ledger_records(t_rows, o_rows, c_rows)


async def creative_ledgers(conn, user_id: str, *, subjects: set[str], deals: set[str], now: datetime):
    """All competing touches for cohort buyers, all revisions for their exact linked deals.

    Read in the caller's snapshot. Filter deals by reference before reducing revisions.
    A correction that changes a contact must suppress the old credit too.
    """
    limit = MAX_LEDGER_ROWS + 1
    people = json.dumps(sorted(subjects))
    touches = await conn.fetch(
        """select id,subject,campaign_urn,channel,occurred_at from revenue_touches
           where user_id=$1 and subject in (select jsonb_array_elements_text($2::jsonb))
             and occurred_at <= $3 limit $4""", user_id, people, now, limit)
    outcomes = await conn.fetch(
        """select id,source,source_ref,subject,state,value_minor,currency,closed_at,
                  observed_at,evidence_level,not_creditable_reason from revenue_outcomes
           where user_id=$1 and source='scalar'
             and source_ref in (select jsonb_array_elements_text($2::jsonb))
             and observed_at <= $3 limit $4""", user_id, json.dumps(sorted(deals)), now, limit)
    consents = await conn.fetch(
        """select id,subject,purpose,state,policy_version,captured_at from revenue_consents
           where user_id=$1 and purpose='attribution'
             and subject in (select jsonb_array_elements_text($2::jsonb))
             and captured_at <= $3 limit $4""", user_id, people, now, limit)
    return _ledger_records(touches, outcomes, consents)


def _ledger_records(t_rows, o_rows, c_rows) -> tuple[list[Touch], list[Outcome], list[Consent], bool]:
    truncated = any(len(x) > MAX_LEDGER_ROWS for x in (t_rows, o_rows, c_rows))
    touches = [Touch(id=str(r["id"]), subject=r["subject"], campaign_urn=r["campaign_urn"],
                     channel=r["channel"], occurred_at=r["occurred_at"]) for r in t_rows]
    outcomes = [Outcome(id=str(r["id"]), source=r["source"], source_ref=r["source_ref"],
                        subject=r["subject"], state=r["state"],
                        value_minor=None if r["value_minor"] is None else int(r["value_minor"]),
                        currency=r["currency"], closed_at=r["closed_at"],
                        observed_at=r["observed_at"], evidence_level=r["evidence_level"],
                        not_creditable=r["not_creditable_reason"])
                for r in o_rows]
    consents = [Consent(id=str(r["id"]), subject=r["subject"], purpose=r["purpose"],
                        state=r["state"], captured_at=r["captured_at"],
                        policy_version=r["policy_version"]) for r in c_rows]
    return touches, outcomes, consents, truncated


# -------------------------------------------------------------------- runs


def _summary(d: dict) -> dict:
    result = d.get("result") or {}
    d["totals"] = result.get("totals", {})
    d["revenue"] = result.get("revenue", {})
    return d


async def insert_run(
    *, user_id: str, version: str, model: str, window_days: int, as_of: datetime,
    input_sha256: str, result: dict, created_by: str,
) -> RunRow:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        insert into revenue_runs (user_id, version, model, window_days, as_of,
            input_sha256, result, created_by)
        values ($1, $2, $3, $4, $5, $6, $7::jsonb, $8)
        returning *
        """,
        user_id, version, model, window_days, as_of, input_sha256, json.dumps(result), created_by,
    )
    d = _summary(_json(dict(row), "result"))
    d.pop("user_id", None)
    return RunRow(**d)


async def list_runs(user_id: str, *, limit: int = 50) -> list[RunSummary]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select id, version, model, window_days, as_of, input_sha256, created_by, created_at,
            jsonb_build_object('totals', result->'totals', 'revenue', result->'revenue') as result
        from revenue_runs where user_id = $1 order by created_at desc limit $2
        """,
        user_id, limit,
    )
    out = []
    for r in rows:
        d = _summary(_json(dict(r), "result"))
        d.pop("result", None)
        out.append(RunSummary(**d))
    return out


async def get_run(run_id: UUID, *, user_id: str) -> RunRow | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "select * from revenue_runs where id = $1 and user_id = $2", run_id, user_id)
    if row is None:
        return None
    d = _summary(_json(dict(row), "result"))
    d.pop("user_id", None)
    return RunRow(**d)


async def latest_run(user_id: str) -> RunRow | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "select * from revenue_runs where user_id = $1 order by as_of desc, created_at desc limit 1", user_id)
    if row is None:
        return None
    d = _summary(_json(dict(row), "result"))
    d.pop("user_id", None)
    return RunRow(**d)


# ------------------------------------------------------------- conversions


def _conversion(row) -> ConversionRow:
    d = _json(dict(row), "blocked_reasons", "payload_preview")
    d.pop("user_id", None)
    return ConversionRow(**d)


async def upsert_conversion(
    *, user_id: str, outcome_id: UUID, run_id: UUID | None, destination: str, state: str,
    blocked_reasons: list[str], idempotency_key: str, payload_preview: dict,
) -> ConversionRow:
    """One decision per idempotency key. Re-evaluating refreshes a blocked or
    preview decision; an approved one is never reopened by re-evaluation."""
    pool = await get_pool()
    # Reuse any decision created before keys included the exact revision.
    existing = await pool.fetchval(
        """select idempotency_key from revenue_conversions
           where user_id = $1 and outcome_id = $2 and destination = $3
           order by created_at asc limit 1""",
        user_id, outcome_id, destination,
    )
    idempotency_key = existing or idempotency_key
    row = await pool.fetchrow(
        """
        insert into revenue_conversions (user_id, outcome_id, run_id, destination, state,
            blocked_reasons, idempotency_key, payload_preview)
        values ($1, $2, $3, $4, $5, $6::jsonb, $7, $8::jsonb)
        on conflict (user_id, idempotency_key) do update set
            run_id = excluded.run_id,
            state = excluded.state,
            blocked_reasons = excluded.blocked_reasons,
            payload_preview = excluded.payload_preview,
            updated_at = now()
        where revenue_conversions.state <> 'approved'
        returning *
        """,
        user_id, outcome_id, run_id, destination, state, json.dumps(blocked_reasons),
        idempotency_key, json.dumps(payload_preview),
    )
    if row is None:
        row = await pool.fetchrow(
            "select * from revenue_conversions where user_id = $1 and idempotency_key = $2",
            user_id, idempotency_key,
        )
    return _conversion(row)


async def list_conversions(user_id: str, *, limit: int = 200) -> list[ConversionRow]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select c.*, o.title as outcome_title
        from revenue_conversions c
        left join revenue_outcomes o on o.id = c.outcome_id and o.user_id = c.user_id
        where c.user_id = $1 order by c.created_at desc limit $2
        """,
        user_id, limit,
    )
    return [_conversion(r) for r in rows]


async def get_conversion(conversion_id: UUID, *, user_id: str) -> ConversionRow | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        "select * from revenue_conversions where id = $1 and user_id = $2", conversion_id, user_id)
    return _conversion(row) if row else None


async def approve_conversion(conversion_id: UUID, *, user_id: str, approved_by: str) -> ConversionRow | None:
    """preview -> approved, once. Anything else returns None."""
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        update revenue_conversions
        set state = 'approved', approved_by = $3, approved_at = now(), updated_at = now()
        where id = $1 and user_id = $2 and state = 'preview'
          and exists (
              select 1 from revenue_outcomes o
              where o.user_id = $2 and o.id = revenue_conversions.outcome_id and o.state = 'won'
              and not exists (
                  select 1 from revenue_outcomes newer
                  where newer.user_id = o.user_id and newer.source = o.source
                    and newer.source_ref = o.source_ref and newer.id <> o.id
                    and newer.observed_at >= o.observed_at))
        returning *
        """,
        conversion_id, user_id, approved_by,
    )
    return _conversion(row) if row else None


# ------------------------------------------------------------------- audit


async def audit(
    *, user_id: str, actor: str, action: str, actor_email: str = "",
    target_type: str = "", target_id: str = "", detail: dict | None = None,
) -> None:
    pool = await get_pool()
    await pool.execute(
        """
        insert into revenue_audit (user_id, actor, actor_email, action, target_type, target_id, detail)
        values ($1, $2, $3, $4, $5, $6, $7::jsonb)
        """,
        user_id, actor, actor_email, action, target_type, target_id,
        json.dumps(detail or {}, default=str),
    )


async def list_audit(user_id: str, *, limit: int = 200) -> list[AuditRow]:
    pool = await get_pool()
    rows = await pool.fetch(
        """
        select id, actor, actor_email, action, target_type, target_id, detail, created_at
        from revenue_audit where user_id = $1 order by id desc limit $2
        """,
        user_id, limit,
    )
    return [AuditRow(**_json(dict(r), "detail")) for r in rows]


# ------------------------------------------- the campaigns revenue credits


_CAMPAIGN_TABLES = {
    "ad_campaign": "ad_campaigns",
    "article": "articles",
    "video": "jobs",
    "campaign": "campaigns",
}


async def campaign_owned(user_id: str, urn: str) -> bool:
    """A touch may only credit a Marketer object the caller owns."""
    p = parse_urn(urn)
    if p is None or p.app != "marketer" or p.kind not in _CAMPAIGN_TABLES:
        return False
    try:
        local = UUID(p.id)
    except ValueError:
        return False
    pool = await get_pool()
    table = _CAMPAIGN_TABLES[p.kind]
    row = await pool.fetchrow(f"select 1 from {table} where id = $1 and user_id = $2", local, user_id)
    return row is not None


async def outcome_meta(user_id: str, outcome_ids: list[str]) -> dict[str, dict]:
    """Title and source of each named outcome the caller owns."""
    ids: list[UUID] = []
    for oid in outcome_ids:
        try:
            ids.append(UUID(oid))
        except (ValueError, TypeError):
            continue
    if not ids:
        return {}
    pool = await get_pool()
    rows = await pool.fetch(
        "select id, source, title from revenue_outcomes where user_id = $1 and id = any($2::uuid[])",
        user_id, ids,
    )
    return {str(r["id"]): {"source": r["source"], "title": r["title"]} for r in rows}


async def campaign_names(user_id: str, urns: list[str]) -> dict[str, str]:
    """Display names for campaign URNs the caller owns (missing ones absent)."""
    by_kind: dict[str, list[UUID]] = {}
    for urn in urns:
        p = parse_urn(urn)
        if p is None or p.app != "marketer" or p.kind not in _CAMPAIGN_TABLES:
            continue
        try:
            by_kind.setdefault(p.kind, []).append(UUID(p.id))
        except ValueError:
            continue
    if not by_kind:
        return {}
    pool = await get_pool()
    names: dict[str, str] = {}
    label_sql = {
        "ad_campaign": "name",
        "article": "coalesce(nullif(title, ''), topic)",
        "video": "coalesce(nullif(payload->>'topic', ''), 'Video for ' || platform)",
        "campaign": "name",
    }
    for kind, ids in by_kind.items():
        rows = await pool.fetch(
            f"select id, {label_sql[kind]} as label from {_CAMPAIGN_TABLES[kind]} "
            "where user_id = $1 and id = any($2::uuid[])",
            user_id, ids,
        )
        for r in rows:
            names[f"urn:admetos:marketer:{kind}:{r['id']}"] = r["label"] or ""
    return names


async def outcome_is_current(user_id: str, outcome: OutcomeRow) -> bool:
    """A later or conflicting report invalidates evidence for this exact row."""
    pool = await get_pool()
    return bool(await pool.fetchval(
        """select not exists (
              select 1 from revenue_outcomes
              where user_id = $1 and source = $2 and source_ref = $3
                and observed_at >= $4 and id <> $5)""",
        user_id, outcome.source, outcome.source_ref, outcome.observed_at, outcome.id,
    ))


async def evidence_changed(user_id: str, cutoff: datetime) -> bool:
    """Late reports and attribution permission changes require fresh proof."""
    pool = await get_pool()
    return bool(await pool.fetchval(
        """select exists (select 1 from revenue_outcomes where user_id = $1
                            and (created_at > $2 or observed_at > $2))
            or exists (select 1 from revenue_touches where user_id = $1
                            and (created_at > $2 or occurred_at > $2))
            or exists (select 1 from revenue_consents where user_id = $1
                            and purpose = 'attribution' and (created_at > $2 or captured_at > $2))""",
        user_id, cutoff,
    ))


async def campaign_spend_minor(user_id: str, urn: str, *, days: int, as_of: datetime | None = None) -> int | None:
    """Spend over completed UTC days at the same cutoff as the proof."""
    from ..revenue.engine import reporting_period

    p = parse_urn(urn)
    if p is None or p.app != "marketer":
        return None
    try:
        local = UUID(p.id)
    except ValueError:
        return None
    if not await campaign_owned(user_id, urn):
        return None
    since, until = reporting_period(as_of or datetime.now(UTC), days)
    pool = await get_pool()
    if p.kind == "ad_campaign":
        total = await pool.fetchval(
            "select coalesce(sum(spend_usd), 0) from ad_metrics_daily "
            "where user_id = $1 and campaign_id = $2 and date >= $3::date and date < $4::date",
            user_id, local, since.date(), until.date(),
        )
    elif p.kind == "campaign":
        total = await pool.fetchval(
            """
            select coalesce(sum(sl.cost_usd), 0) from spend_ledger sl
            left join jobs j on j.id = sl.job_id
            where sl.user_id = $1 and j.campaign_id = $2 and sl.created_at >= $3 and sl.created_at < $4
            """,
            user_id, local, since, until,
        )
    elif p.kind == "video":
        total = await pool.fetchval(
            "select coalesce(sum(cost_usd), 0) from spend_ledger "
            "where user_id = $1 and job_id = $2 and created_at >= $3 and created_at < $4",
            user_id, local, since, until,
        )
    else:
        # Article spend is metered per niche, not per article; there is no
        # honest per-article figure to report.
        return None
    return int((Decimal(total) * 100).quantize(Decimal(1)))
