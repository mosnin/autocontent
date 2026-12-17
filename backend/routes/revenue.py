"""Revenue REST surface (/api/v1/revenue): consents, touches, outcomes,
attribution runs, campaign proof, conversion policy, and the audit log.

Fail-closed throughout, the rules Callix shipped with:

- a touch is refused unless the subject granted attribution consent at the
  time, its campaign is one of the caller's, and its subject is an opaque
  handle (never a raw email or phone number);
- an outcome names the deal by its URN in the system that owns it; Marketer
  never invents one and never stores a CRM record;
- nothing here is sample data: an account with no records sees an empty
  state, never a demo;
- a conversion may only leave the default "blocked" state once the kill
  switch is off, consent for conversion feedback is on record, the outcome
  is attributed, and (by default) a person approved it.

Every route is user-scoped. The Scalar webhook is the one unauthenticated
route: it is signed by the Admetos event bus instead.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from marketer import admetos_bus
from marketer.db import get_pool
from marketer.repos import revenue as repo
from marketer.revenue import claims, engine, experiments, opportunities
from marketer.revenue.capture import CAPTURE_POLICY_VERSION, apply_capture_policy
from marketer.revenue.contracts import (
    ENGINE_VERSION,
    Outcome,
    campaign_channel,
    subject_problem,
)
from marketer.revenue.sources import (
    SourceRefused,
    all_sources,
    peek_org,
    scalar_source,
    validate_outcome_fields,
)
from marketer.services.revenue_signal import campaign_evidence, inputs_changed

from ..auth import AuthCtx, CurrentUser, require_person

log = logging.getLogger(__name__)
router = APIRouter()

# The bus's own limit on an envelope (Admetos events spec): anything larger
# is not a delivery.
MAX_EVENT_BYTES = 128 * 1024


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _refuse(e: SourceRefused) -> HTTPException:
    return HTTPException(e.status, e.reason)


# ------------------------------------------------------------------ overview


@router.get("/overview")
async def overview(ctx: AuthCtx = CurrentUser) -> dict:
    """The Revenue home: the latest run's proven revenue by campaign, the
    ledgers' sizes, and what needs a person. Empty when nothing is recorded."""
    policy = await repo.get_policy(ctx.user_id)
    run = await repo.latest_run(ctx.user_id)
    pool = await get_pool()
    counts = await pool.fetchrow(
        """
        select
          (select count(*) from revenue_touches where user_id = $1) as touches,
          (select count(distinct (source, source_ref)) from revenue_outcomes where user_id = $1) as deals,
          (select count(distinct subject) from revenue_consents where user_id = $1) as subjects,
          (select count(*) from revenue_conversions where user_id = $1 and state = 'preview') as awaiting
        """,
        ctx.user_id,
    )
    campaigns: list[dict] = []
    stale = run is not None and await inputs_changed(ctx.user_id, run, policy)
    if run is not None and not stale:
        rows = run.result.get("rows", [])[:12]
        names = await repo.campaign_names(ctx.user_id, [r["campaign_urn"] for r in rows])
        pol = policy.engine()
        for r in rows:
            proof = engine.campaign_proof(
                campaign_urn=r["campaign_urn"], run=run.result, policy=pol,
                spend_minor=None, spend_currency=r["currency"],
            )
            campaigns.append({
                "campaign_urn": r["campaign_urn"],
                "name": names.get(r["campaign_urn"], ""),
                "channel": r["channel"],
                "currency": r["currency"],
                "revenue_minor": r["revenue_minor"],
                "won_outcomes": r["won_outcomes"],
                "signed_outcomes": r.get("signed_outcomes", 0),
                "proof": proof.status,
            })
    return {
        "engine": ENGINE_VERSION,
        "needs_refresh": stale,
        "policy": policy.model_dump(mode="json"),
        "sources": [s.describe() for s in all_sources()],
        "counts": {k: int(counts[k]) for k in ("touches", "deals", "subjects", "awaiting")},
        "latest_run": (
            {
                "id": str(run.id), "as_of": run.as_of.isoformat(), "model": run.model,
                "window_days": run.window_days, "totals": run.totals, "revenue": run.revenue,
                "limitations": run.result.get("limitations", []),
            }
            if run else None
        ),
        "campaigns": campaigns,
    }


@router.get("/sources")
async def sources(ctx: AuthCtx = CurrentUser) -> list[dict]:
    """Which revenue sources can report deals, and how much each is trusted."""
    return [s.describe() for s in all_sources()]


# -------------------------------------------------------------------- policy


@router.get("/policy", response_model=repo.RevenuePolicy)
async def get_policy(ctx: AuthCtx = CurrentUser) -> repo.RevenuePolicy:
    return await repo.get_policy(ctx.user_id)


class PolicyBody(BaseModel):
    deliveries_enabled: bool | None = None
    require_approval: bool | None = None
    require_signed_source: bool | None = None
    min_outcomes_for_proof: int | None = Field(default=None, ge=1, le=1000)
    attribution_model: Literal["last_eligible_touch", "first_eligible_touch"] | None = None
    window_days: int | None = Field(default=None, ge=1, le=365)


@router.patch("/policy", response_model=repo.RevenuePolicy)
async def set_policy(body: PolicyBody, ctx: AuthCtx = CurrentUser) -> repo.RevenuePolicy:
    """Change the revenue policy. Every change, the kill switch especially,
    is written to the audit log with the before and after values."""
    before = await repo.get_policy(ctx.user_id)
    changes = {k: getattr(body, k) for k in body.model_fields_set if getattr(body, k) is not None}
    after = await repo.set_policy(ctx.user_id, **changes)
    await repo.audit(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action="policy.changed", target_type="policy", target_id=ctx.user_id,
        detail={
            "before": before.model_dump(mode="json", exclude={"updated_at"}),
            "after": after.model_dump(mode="json", exclude={"updated_at"}),
        },
    )
    return after


# ------------------------------------------------------------------ consents


class ConsentBody(BaseModel):
    subject: str = Field(min_length=1, max_length=256)
    purpose: Literal["attribution", "conversion_feedback"]
    state: Literal["granted", "denied", "revoked"]
    policy_version: str = Field(min_length=1, max_length=64)
    captured_at: datetime | None = None


@router.post("/consents", response_model=repo.ConsentRow, status_code=201)
async def record_consent(body: ConsentBody, ctx: AuthCtx = CurrentUser) -> repo.ConsentRow:
    """Append a consent record. Consent is never edited: a revocation is a
    new record, and the newest one in force decides."""
    if why := subject_problem(body.subject):
        raise HTTPException(422, why)
    captured = _aware(body.captured_at) if body.captured_at else _now()
    if captured > _now():
        raise HTTPException(422, "captured_at cannot be in the future")
    row = await repo.add_consent(
        user_id=ctx.user_id, subject=body.subject, purpose=body.purpose,
        state=body.state, policy_version=body.policy_version, captured_at=captured,
    )
    await repo.audit(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action=f"consent.{body.state}", target_type="consent", target_id=str(row.id),
        detail={"purpose": body.purpose, "policy_version": body.policy_version},
    )
    return row


@router.get("/consents", response_model=list[repo.ConsentRow])
async def list_consents(
    subject: str | None = None, limit: int = Query(200, ge=1, le=1000),
    ctx: AuthCtx = CurrentUser,
) -> list[repo.ConsentRow]:
    return await repo.list_consents(ctx.user_id, subject=subject, limit=limit)


# ------------------------------------------------------------------- touches


class TouchBody(BaseModel):
    subject: str = Field(min_length=1, max_length=256)
    # urn:admetos:marketer:<ad_campaign|article|video|campaign>:<id>
    campaign_urn: str = Field(min_length=1, max_length=256)
    occurred_at: datetime | None = None
    fields: dict[str, object] = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=128)


@router.post("/touches", status_code=201)
async def record_touch(body: TouchBody, ctx: AuthCtx = CurrentUser) -> dict:
    """Record one consented touch between a subject and a campaign. Refused
    (409) without attribution consent in force at the time of the touch;
    refused (404) when the campaign is not one of yours."""
    if body.idempotency_key.startswith("scalar-response:"):
        raise HTTPException(422, "reserved response key")
    if why := subject_problem(body.subject):
        raise HTTPException(422, why)
    channel = campaign_channel(body.campaign_urn)
    if channel is None:
        raise HTTPException(
            422, "campaign_urn must be urn:admetos:marketer:<ad_campaign|article|video|campaign>:<id>")
    if not await repo.campaign_owned(ctx.user_id, body.campaign_urn):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "campaign not found")
    occurred = _aware(body.occurred_at) if body.occurred_at else _now()
    if occurred > _now():
        raise HTTPException(422, "occurred_at cannot be in the future")
    consent = await repo.consent_in_force(ctx.user_id, body.subject, "attribution", occurred)
    if consent is None or consent.state != "granted":
        raise HTTPException(status.HTTP_409_CONFLICT, "no attribution consent in force for this subject")
    current = await repo.consent_in_force(ctx.user_id, body.subject, "attribution", _now())
    if current is None or current.state != "granted":
        raise HTTPException(status.HTTP_409_CONFLICT, "attribution consent is no longer active")
    kept, decisions = apply_capture_policy(body.fields, consent_granted=True)
    row, created = await repo.add_touch(
        user_id=ctx.user_id, subject=body.subject, campaign_urn=body.campaign_urn,
        channel=channel, occurred_at=occurred, fields=kept,
        field_decisions=[d.__dict__ for d in decisions], idempotency_key=body.idempotency_key,
    )
    if not created and (row.subject != body.subject or row.campaign_urn != body.campaign_urn):
        raise HTTPException(status.HTTP_409_CONFLICT, "touch key already used for a different subject or campaign")
    return {
        "touch": row.model_dump(mode="json"),
        "created": created,
        "capture_policy": CAPTURE_POLICY_VERSION,
    }


@router.get("/touches", response_model=list[repo.TouchRow])
async def list_touches(
    campaign_urn: str | None = None, limit: int = Query(200, ge=1, le=1000),
    ctx: AuthCtx = CurrentUser,
) -> list[repo.TouchRow]:
    return await repo.list_touches(ctx.user_id, campaign_urn=campaign_urn, limit=limit)


# ------------------------------------------------------------------ outcomes


class OutcomeBody(BaseModel):
    # The deal's URN in the system that owns it, e.g. urn:admetos:scalar:deal:<id>.
    source_ref: str = Field(min_length=1, max_length=256)
    subject: str | None = Field(default=None, max_length=256)
    state: Literal["open", "won", "lost"]
    value_minor: int = Field(ge=0)
    currency: str = "USD"
    closed_at: datetime | None = None
    idempotency_key: str = Field(min_length=1, max_length=128)
    # The deal's name, for display (never a person's name or email).
    title: str | None = Field(default=None, max_length=200)


@router.post("/outcomes", status_code=201)
async def report_outcome(body: OutcomeBody, ctx: AuthCtx = CurrentUser) -> dict:
    """Report a deal's state from any system (the provider-neutral source).
    Recorded as api_reported: it counts as proof only if your policy allows
    unsigned sources."""
    currency = body.currency.upper()
    try:
        validate_outcome_fields(
            source_ref=body.source_ref, subject=body.subject, state=body.state,
            value_minor=body.value_minor, currency=currency,
        )
    except SourceRefused as e:
        raise _refuse(e) from e
    closed = _aware(body.closed_at) if body.closed_at else None
    if closed and closed > _now():
        raise HTTPException(422, "closed_at cannot be in the future")
    row, created = await repo.add_outcome(
        user_id=ctx.user_id, source="api", event_id=body.idempotency_key,
        source_ref=body.source_ref, subject=body.subject, state=body.state,
        value_minor=body.value_minor, currency=currency, closed_at=closed,
        observed_at=_now(), evidence_level="api_reported",
        title=(body.title or "").strip() or None,
    )
    if created:
        await repo.audit(
            user_id=ctx.user_id, actor="user", actor_email=ctx.email,
            action="outcome.reported", target_type="outcome", target_id=str(row.id),
            detail={"source": "api", "source_ref": body.source_ref, "state": body.state},
        )
    return {"outcome": row.model_dump(mode="json"), "created": created}


@router.get("/outcomes", response_model=list[repo.OutcomeRow])
async def list_outcomes(
    limit: int = Query(200, ge=1, le=1000), ctx: AuthCtx = CurrentUser
) -> list[repo.OutcomeRow]:
    """The current state of every deal a source has reported."""
    return await repo.list_outcomes(ctx.user_id, limit=limit)


# ---------------------------------------------------------------------- runs


class RunBody(BaseModel):
    as_of: datetime | None = None


@router.post("/runs", status_code=201)
async def create_run(body: RunBody | None = None, ctx: AuthCtx = CurrentUser) -> dict:
    """Run attribution over the current ledgers and keep the result. A run
    is reproducible: the same ledgers and policy give the same rows."""
    as_of = _aware(body.as_of) if body and body.as_of else _now()
    if as_of > _now():
        raise HTTPException(422, "as_of cannot be in the future")
    policy = await repo.get_policy(ctx.user_id)
    touches, outcomes, consents, truncated = await repo.load_ledgers(ctx.user_id, as_of=as_of)
    if truncated:
        raise HTTPException(
            413, f"more than {repo.MAX_LEDGER_ROWS} rows in a ledger; narrow the window before running")
    run = engine.attribute(
        touches=touches, outcomes=outcomes, consents=consents,
        policy=policy.engine(), as_of=as_of,
    )
    result = engine.run_to_dict(run)
    fingerprint = engine.stable_hash({
        "policy": policy.model_dump(mode="json", exclude={"updated_at"}),
        "as_of": run.as_of,
        "touches": sorted(t.id for t in touches),
        "outcomes": sorted(o.id for o in outcomes),
        "consents": sorted(c.id for c in consents),
    })
    stored = await repo.insert_run(
        user_id=ctx.user_id, version=run.version, model=run.model,
        window_days=run.window_days, as_of=as_of, input_sha256=fingerprint,
        result=result, created_by=ctx.email or ctx.user_id,
    )
    await repo.audit(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action="run.created", target_type="run", target_id=str(stored.id),
        detail={"totals": run.totals, "input_sha256": fingerprint},
    )
    return stored.model_dump(mode="json")


@router.get("/runs", response_model=list[repo.RunSummary])
async def list_runs(
    limit: int = Query(50, ge=1, le=200), ctx: AuthCtx = CurrentUser
) -> list[repo.RunSummary]:
    return await repo.list_runs(ctx.user_id, limit=limit)


@router.get("/runs/{run_id}")
async def get_run(run_id: UUID, ctx: AuthCtx = CurrentUser) -> dict:
    """One run with its evidence chains, campaign names, and a fresh
    reconciliation against the ledgers it was computed from."""
    run = await repo.get_run(run_id, user_id=ctx.user_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    touches, outcomes, _consents, _ = await repo.load_ledgers(ctx.user_id, as_of=run.as_of)
    issues = engine.reconcile(run.result, outcomes=outcomes, touches=touches)
    urns = {r["campaign_urn"] for r in run.result.get("rows", [])}
    for ev in run.result.get("outcomes", []):
        if ev.get("campaign_urn"):
            urns.add(ev["campaign_urn"])
        for step in ev.get("chain", []):
            if step.get("kind") == "touch" and " touch on " in step.get("detail", ""):
                urns.add(step["detail"].split(" touch on ", 1)[1])
    out = run.model_dump(mode="json")
    out["campaign_names"] = await repo.campaign_names(ctx.user_id, sorted(urns))
    # What each deal is called and which source reported it, for display.
    out["outcome_meta"] = await repo.outcome_meta(
        ctx.user_id, [e["outcome_id"] for e in run.result.get("outcomes", [])])
    out["reconciliation"] = {"ok": not issues, "issues": [i.__dict__ for i in issues]}
    return out


# --------------------------------------------------------------------- proof


@router.get("/proof")
async def campaign_proof(
    campaign_urn: str = Query(..., min_length=1, max_length=256), ctx: AuthCtx = CurrentUser
) -> dict:
    """What the latest run proves about one campaign, with Marketer's own
    spend over 30 completed UTC days. Read this before scaling a budget:
    it never says "scale", only what closed revenue stands behind it."""
    if campaign_channel(campaign_urn) is None:
        raise HTTPException(422, "campaign_urn must be a Marketer campaign URN")
    if not await repo.campaign_owned(ctx.user_id, campaign_urn):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "campaign not found")
    return await campaign_evidence(ctx.user_id, campaign_urn)


# --------------------------------------------------------------- conversions


class ConversionBody(BaseModel):
    outcome_id: UUID
    destination: Literal["google_ads", "meta_ads"]


async def _evaluate(ctx: AuthCtx, outcome_id: UUID, destination: str, approved_by: str | None):
    outcome = await repo.get_outcome(outcome_id, user_id=ctx.user_id)
    if outcome is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "outcome not found")
    policy = await repo.get_policy(ctx.user_id)
    run = await repo.latest_run(ctx.user_id)
    evidence = None
    if (run is not None and not await inputs_changed(ctx.user_id, run, policy)
            and await repo.outcome_is_current(ctx.user_id, outcome)):
        evidence = next(
            (e for e in run.result.get("outcomes", [])
             if e.get("outcome_id") == str(outcome.id) and e.get("source_ref") == outcome.source_ref
             and e.get("source") == outcome.source and e.get("attributed") and e.get("state") == "won"
             and e.get("value_minor") == outcome.value_minor and e.get("currency") == outcome.currency),
            None,
        )
    consent = (
        await repo.consent_in_force(ctx.user_id, outcome.subject, "conversion_feedback", _now())
        if outcome.subject else None
    )
    decision = engine.evaluate_conversion(
        outcome=Outcome(
            id=str(outcome.id), source=outcome.source, source_ref=outcome.source_ref,
            subject=outcome.subject, state=outcome.state, value_minor=outcome.value_minor,
            currency=outcome.currency, closed_at=outcome.closed_at,
            observed_at=outcome.observed_at, evidence_level=outcome.evidence_level,
            not_creditable=outcome.not_creditable_reason,
        ),
        evidence=evidence, conversion_consent=consent, policy=policy.engine(),
        destination=destination, approved_by=approved_by,  # type: ignore[arg-type]
    )
    return outcome, run, decision


@router.post("/conversions", status_code=201, response_model=repo.ConversionRow)
async def evaluate_conversion(body: ConversionBody, ctx: AuthCtx = CurrentUser) -> repo.ConversionRow:
    """Decide whether a closed deal may go back to an ad platform as an
    offline conversion. The answer is blocked (with named reasons), preview
    (waiting for a person) or approved. Nothing is sent by this call."""
    outcome, run, decision = await _evaluate(ctx, body.outcome_id, body.destination, None)
    row = await repo.upsert_conversion(
        user_id=ctx.user_id, outcome_id=outcome.id, run_id=run.id if run else None,
        destination=decision.destination, state=decision.state,
        blocked_reasons=decision.blocked_reasons, idempotency_key=decision.idempotency_key,
        payload_preview=decision.payload_preview,
    )
    await repo.audit(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action=f"conversion.{row.state}", target_type="conversion", target_id=str(row.id),
        detail={"destination": row.destination, "blocked_reasons": row.blocked_reasons},
    )
    return row


@router.get("/conversions", response_model=list[repo.ConversionRow])
async def list_conversions(
    limit: int = Query(200, ge=1, le=1000), ctx: AuthCtx = CurrentUser
) -> list[repo.ConversionRow]:
    return await repo.list_conversions(ctx.user_id, limit=limit)


@router.post("/conversions/{conversion_id}/approve", response_model=repo.ConversionRow)
async def approve_conversion(conversion_id: UUID, ctx: AuthCtx = CurrentUser) -> repo.ConversionRow:
    """A person approves one previewed conversion. The policy is evaluated
    again at this moment; if anything changed (consent revoked, kill switch
    engaged) the approval is refused with the reasons. Single use."""
    require_person(ctx, "approves conversions")
    current = await repo.get_conversion(conversion_id, user_id=ctx.user_id)
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversion not found")
    if current.state != "preview":
        raise HTTPException(status.HTTP_409_CONFLICT, f"conversion is {current.state}, not awaiting approval")
    approver = ctx.email or ctx.user_id
    _outcome, run, decision = await _evaluate(ctx, current.outcome_id, current.destination, approver)
    if decision.state != "approved":
        await repo.upsert_conversion(
            user_id=ctx.user_id, outcome_id=current.outcome_id, run_id=run.id if run else None,
            destination=decision.destination, state="blocked",
            blocked_reasons=decision.blocked_reasons, idempotency_key=current.idempotency_key,
            payload_preview=decision.payload_preview,
        )
        await repo.audit(
            user_id=ctx.user_id, actor="user", actor_email=ctx.email,
            action="conversion.approval_refused", target_type="conversion",
            target_id=str(conversion_id), detail={"blocked_reasons": decision.blocked_reasons},
        )
        raise HTTPException(status.HTTP_409_CONFLICT, "blocked: " + ", ".join(decision.blocked_reasons))
    row = await repo.approve_conversion(conversion_id, user_id=ctx.user_id, approved_by=approver)
    if row is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "conversion was already decided")
    await repo.audit(
        user_id=ctx.user_id, actor="user", actor_email=ctx.email,
        action="conversion.approved", target_type="conversion", target_id=str(row.id),
        detail={"destination": row.destination},
    )
    return row


# --------------------------------------------------------------------- audit


@router.get("/audit", response_model=list[repo.AuditRow])
async def list_audit(
    limit: int = Query(200, ge=1, le=1000), ctx: AuthCtx = CurrentUser
) -> list[repo.AuditRow]:
    """Append-only log of every policy change, consent, run and decision."""
    return await repo.list_audit(ctx.user_id, limit=limit)


# ------------------------------------------------------------ Scalar webhook


@router.post("/sources/scalar/events", status_code=202)
async def scalar_events(
    request: Request, admetos_signature: str | None = Header(default=None),
) -> dict:
    """Scalar closures, corrections and reopenings from the Admetos event bus.
    Signed with the secret of the delivering org's own subscription, never
    authenticated by a user token. Off (503) unless the bus is configured.
    The event's org must map to exactly one Marketer account; a verified
    event for any other org is acknowledged and ignored (a 4xx would only
    make the bus retry and dead-letter it). Redeliveries are no-ops."""
    source = scalar_source()
    # The bus's trace (its traceparent): calls back to Admetos below are spans of it.
    trace_id = admetos_bus.continue_trace(request.headers.get("traceparent"))
    cfg = admetos_bus.bus_config()
    if cfg is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the Scalar revenue source is not configured")
    body = await request.body()
    if len(body) > MAX_EVENT_BYTES:
        raise HTTPException(413, "event too large")
    org_id = peek_org(body)
    try:
        peek = json.loads(body)
    except ValueError:
        peek = None
    kind = peek.get("type") if isinstance(peek, dict) else None
    # The untrusted type only narrows the candidate secrets. Verify the
    # complete body and enforce the exact signature scope before any write.
    allowed = (*admetos_bus.CONSUMED_EVENT_TYPES, *admetos_bus.OPPORTUNITY_TYPES)
    filters = (kind,) if kind in allowed else ()
    secrets = await admetos_bus.held_secrets(org_id, cfg, filters) if org_id and filters else []
    try:
        if kind in admetos_bus.OPPORTUNITY_TYPES:
            event, data = opportunities.parse_receipt(body, admetos_signature, secrets, now=_now())
        else:
            report = source.parse(body, admetos_signature, secrets)
    except SourceRefused as exc:
        raise _refuse(exc) from exc
    pool = await get_pool()
    users = await pool.fetch("select id from users where admetos_org_id = $1 limit 2", org_id)
    if len(users) != 1:
        log.warning("revenue.scalar: org %s maps to %d accounts; ignored trace=%s", org_id, len(users), trace_id)
        return {"accepted": False, "ignored": "org is not mapped to exactly one account"}
    user_id = users[0]["id"]
    if kind in admetos_bus.OPPORTUNITY_TYPES:
        try:
            return await opportunities.ingest(user_id, event, data)
        except SourceRefused as exc:
            raise _refuse(exc) from exc
    row, created = await repo.add_outcome(
        user_id=user_id, source=report.source, event_id=report.event_id,
        source_ref=report.source_ref, subject=report.subject, state=report.state,
        value_minor=report.value_minor, currency=report.currency, closed_at=report.closed_at,
        observed_at=report.observed_at, evidence_level=report.evidence_level,
        raw_sha256=report.raw_sha256, not_creditable_reason=report.not_creditable,
        title=report.title,
    )
    if not created and (
        row.source_ref, row.subject, row.state, row.value_minor, row.currency,
        row.closed_at, row.observed_at, row.not_creditable_reason,
    ) != (
        report.source_ref, report.subject, report.state, report.value_minor, report.currency,
        report.closed_at, report.observed_at, report.not_creditable,
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "event id reused for a different outcome")
    if created:
        detail = {"source": "scalar", "source_ref": report.source_ref, "state": report.state}
        if report.not_creditable:
            detail["not_creditable"] = report.not_creditable
        await repo.audit(
            user_id=user_id, actor="scalar", action="outcome.reported",
            target_type="outcome", target_id=str(row.id), detail=detail,
        )
    return {"accepted": True, "duplicate": not created}


class VariantBody(BaseModel):
    campaign_id: UUID
    creative_id: UUID
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.get("/variants")
async def list_variants(ctx: AuthCtx = CurrentUser) -> list[dict]:
    return await opportunities.variants(ctx.user_id)


@router.post("/variants", status_code=201)
async def issue_variant(body: VariantBody, ctx: AuthCtx = CurrentUser) -> dict:
    require_person(ctx, "issues campaign references")
    try:
        return await opportunities.issue(ctx.user_id, body.campaign_id, body.creative_id, body.fingerprint)
    except SourceRefused as exc:
        raise _refuse(exc) from exc


@router.get("/opportunities/{campaign_id}")
async def opportunity_report(campaign_id: UUID, ctx: AuthCtx = CurrentUser) -> dict:
    try:
        return await opportunities.report(ctx.user_id, campaign_id, _now())
    except SourceRefused as exc:
        raise _refuse(exc) from exc


class RetestBody(BaseModel):
    candidate: UUID
    control: UUID


@router.get("/experiments/{campaign_id}")
async def experiment_status(campaign_id: UUID, ctx: AuthCtx = CurrentUser) -> dict:
    try:
        return await experiments.track(ctx.user_id, campaign_id, _now())
    except SourceRefused as exc:
        raise _refuse(exc) from exc


@router.post("/experiments/{campaign_id}")
async def register_experiment(campaign_id: UUID, body: RetestBody, ctx: AuthCtx = CurrentUser) -> dict:
    require_person(ctx, "registers prospective observations")
    try:
        return await experiments.track(ctx.user_id, campaign_id, _now(), (body.candidate, body.control))
    except SourceRefused as exc:
        raise _refuse(exc) from exc


class ApprovalBody(BaseModel):
    build: str = Field(min_length=1, max_length=200)


@router.post("/claims/{campaign_id}/{incident}/review")
async def review_repair(campaign_id: UUID, incident: UUID, body: ApprovalBody, ctx: AuthCtx = CurrentUser) -> dict:
    require_person(ctx, "reviews product evidence")
    try:
        return await claims.approve(ctx.user_id, campaign_id, incident, body.build, _now())
    except SourceRefused as exc:
        raise _refuse(exc) from exc
