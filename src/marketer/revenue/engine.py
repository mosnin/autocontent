"""The revenue-proof engine: pure functions, no I/O.

Ported from Callix and fitted to Marketer's campaigns. Four jobs:

1. ``attribute``: join consented touches to closed outcomes and say, for
   every outcome, which campaign gets the credit and the evidence behind it,
   or why nothing does.
2. ``reconcile``: re-check a stored run against the canonical ledgers, so a
   row whose revenue no longer matches its outcomes is caught, not shown.
3. ``guard_cohort``: a Wilson interval with sample, outcome and width guards
   before any rate is allowed to inform a decision.
4. ``campaign_proof`` / ``evaluate_conversion``: the two places revenue
   turns into an action (scaling spend, sending a conversion back to an ad
   platform). Both fail closed.

Every conclusion is descriptive. Nothing here claims a campaign caused a
deal, and no field allows it to.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from .contracts import (
    ENGINE_VERSION,
    AttributionRow,
    AttributionRun,
    Consent,
    EvidenceStep,
    Outcome,
    OutcomeEvidence,
    Policy,
    Touch,
)

# ------------------------------------------------------------------ helpers


# Plain sentences for the evidence chain: people and agents read these, so
# they name things the way the product does, never the engine's codes.
_SOURCE_NAME = {"scalar": "Scalar", "api": "the API"}
_STATE_WORD = {"won": "Won", "lost": "Lost", "open": "Open"}
_MODEL_SENTENCE = {
    "last_eligible_touch": "Credited to the last eligible touch",
    "first_eligible_touch": "Credited to the first eligible touch",
}


def _outcome_sentence(o: Outcome) -> str:
    state = _STATE_WORD.get(o.state, o.state)
    if o.evidence_level == "signed_source":
        return f"{state} in {_SOURCE_NAME.get(o.source, o.source)}, signed by the source."
    return f"{state}, reported through {_SOURCE_NAME.get(o.source, 'the API')}, not signed."


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def stable_hash(value: object) -> str:
    """sha256 of a canonical JSON serialization. Used for idempotency keys
    and run input fingerprints; never for secrets."""
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def latest_outcomes(outcomes: Iterable[Outcome]) -> list[Outcome]:
    """One outcome per deal: the newest observation of each (source,
    source_ref). Outcomes are an append-only ledger, so an open deal that
    later closed has two rows and only the later one is current."""
    best: dict[tuple[str, str], Outcome] = {}
    for o in outcomes:
        key = (o.source, o.source_ref)
        cur = best.get(key)
        if cur is None or _utc(o.observed_at) > _utc(cur.observed_at):
            best[key] = o
        elif _utc(o.observed_at) == _utc(cur.observed_at):
            newest = max(cur, o, key=lambda x: x.id)
            if o.source == "scalar" and cur != o:
                # Distinct ledger records for one revision cannot prove a win.
                newest = replace(newest, state="open", value_minor=None, currency=None,
                                 closed_at=None, not_creditable="conflicting_revision")
            best[key] = newest
    return sorted(best.values(), key=lambda o: (_utc(o.observed_at), o.id))


def consent_at(
    consents: Iterable[Consent], subject: str, purpose: str, at: datetime
) -> Consent | None:
    """The subject's consent record for `purpose` in force at `at`: the
    newest one captured at or before that instant."""
    at = _utc(at)
    found: Consent | None = None
    for c in consents:
        if c.subject != subject or c.purpose != purpose:
            continue
        if _utc(c.captured_at) > at:
            continue
        if found is None or (_utc(c.captured_at), c.state != "granted", c.id) > (
            _utc(found.captured_at), found.state != "granted", found.id
        ):
            found = c
    return found


# -------------------------------------------------------------- attribution


def _touch_consent(
    consents: list[Consent], touch: Touch, as_of: datetime
) -> tuple[Consent | None, str | None]:
    """The consent that makes a touch eligible, or the reason it is not.
    Two checks: attribution was granted when the touch happened, and it has
    not been denied or revoked since (as of the run)."""
    then = consent_at(consents, touch.subject, "attribution", touch.occurred_at)
    if then is None or then.state != "granted":
        return None, "consent_missing"
    # A new grant permits new touches. It cannot restore a revoked historical touch.
    if any(c.subject == touch.subject and c.purpose == "attribution" and c.state != "granted"
           and _utc(touch.occurred_at) <= _utc(c.captured_at) <= _utc(as_of) for c in consents):
        return None, "consent_withdrawn"
    return then, None


def attribute(
    *,
    touches: list[Touch],
    outcomes: list[Outcome],
    consents: list[Consent],
    policy: Policy,
    as_of: datetime,
) -> AttributionRun:
    as_of = _utc(as_of)
    window = timedelta(days=policy.window_days)
    by_subject: dict[str, list[Touch]] = defaultdict(list)
    for t in touches:
        if _utc(t.occurred_at) <= as_of:
            by_subject[t.subject].append(t)

    # Filter before reducing. A later correction must not erase a past win.
    current = latest_outcomes(o for o in outcomes if _utc(o.observed_at) <= as_of)
    rows: dict[tuple[str, str], AttributionRow] = {}
    evidence: list[OutcomeEvidence] = []
    revenue: dict[str, dict[str, int]] = defaultdict(lambda: {"won_minor": 0, "attributed_minor": 0})
    counts = {"outcomes": 0, "won": 0, "attributed": 0, "unattributed": 0}
    api_reported_won = 0

    for o in current:
        counts["outcomes"] += 1
        closed = _utc(o.closed_at or o.observed_at)
        ev = OutcomeEvidence(
            outcome_id=o.id, source_ref=o.source_ref, state=o.state,
            value_minor=o.value_minor, currency=o.currency,
            attributed=False, campaign_urn=None, reason="",
            evidence_level=o.evidence_level, source=o.source,
            not_creditable=o.not_creditable, closed_at=_iso(o.closed_at), observed_at=_iso(o.observed_at),
        )
        ev.chain.append(EvidenceStep(
            kind="outcome", ref=o.source_ref,
            detail=_outcome_sentence(o), at=_iso(closed),
        ))
        if o.state != "won":
            ev.reason = "conflicting_revision" if o.not_creditable == "conflicting_revision" else "not_won"
            evidence.append(ev)
            continue
        counts["won"] += 1
        if closed > as_of or o.not_creditable or o.value_minor is None or o.currency is None:
            # On the ledger, never credited: its value is unknown or not in a
            # currency Marketer counts, so any sum it joined would be wrong.
            ev.reason = "not_creditable"
            counts["unattributed"] += 1
            evidence.append(ev)
            continue
        revenue[o.currency]["won_minor"] += o.value_minor
        if o.evidence_level != "signed_source":
            api_reported_won += 1
        if not o.subject:
            ev.reason = "no_identity"
            counts["unattributed"] += 1
            evidence.append(ev)
            continue
        candidates = by_subject.get(o.subject, [])
        if not candidates:
            ev.reason = "no_touch_for_subject"
            counts["unattributed"] += 1
            evidence.append(ev)
            continue
        ev.chain.append(EvidenceStep(
            kind="identity", ref=o.subject,
            detail="The deal and the touches name the same person.",
        ))
        in_window = [t for t in candidates if closed - window <= _utc(t.occurred_at) <= closed]
        eligible: list[tuple[Touch, Consent]] = []
        consent_reason: str | None = None
        for t in in_window:
            c, why = _touch_consent(consents, t, as_of)
            if c is None:
                consent_reason = consent_reason or why
                continue
            eligible.append((t, c))
        if not eligible:
            ev.reason = consent_reason if in_window else "no_touch_in_window"
            counts["unattributed"] += 1
            evidence.append(ev)
            continue
        eligible.sort(key=lambda tc: (_utc(tc[0].occurred_at), tc[0].id))
        credited, consent = eligible[-1] if policy.model == "last_eligible_touch" else eligible[0]
        ev.chain.append(EvidenceStep(
            kind="consent", ref=consent.id,
            detail=f"Agreed to attribution under policy {consent.policy_version}.",
            at=_iso(consent.captured_at),
        ))
        for t, _c in eligible:
            ev.chain.append(EvidenceStep(
                kind="touch", ref=t.id, detail=f"{t.channel} touch on {t.campaign_urn}",
                at=_iso(t.occurred_at),
            ))
        ev.chain.append(EvidenceStep(
            kind="credit", ref=credited.campaign_urn,
            detail=f"{_MODEL_SENTENCE[policy.model]} within {policy.window_days} days.",
        ))
        ev.attributed = True
        ev.campaign_urn = credited.campaign_urn
        ev.reason = "attributed"
        ev.eligible_touch_ids = [t.id for t, _ in eligible]
        evidence.append(ev)
        counts["attributed"] += 1
        revenue[o.currency]["attributed_minor"] += o.value_minor

        key = (credited.campaign_urn, o.currency)
        row = rows.get(key)
        if row is None:
            row = rows[key] = AttributionRow(
                campaign_urn=credited.campaign_urn, channel=credited.channel,
                currency=o.currency, revenue_minor=0, won_outcomes=0,
                outcome_ids=[], touch_ids=[],
            )
        row.revenue_minor += o.value_minor
        row.won_outcomes += 1
        row.outcome_ids.append(o.id)
        row.touch_ids.append(credited.id)
        if o.evidence_level == "signed_source":
            row.signed_outcomes += 1

    # Reach: distinct subjects each campaign touched while attribution
    # consent was in force. The denominator any rate guard uses.
    reach_sets: dict[str, set[str]] = defaultdict(set)
    for subject_touches in by_subject.values():
        for t in subject_touches:
            if _touch_consent(consents, t, as_of)[0] is not None:
                reach_sets[t.campaign_urn].add(t.subject)

    counts["touches"] = sum(len(v) for v in by_subject.values())
    counts["subjects"] = len(by_subject)
    limitations = [
        f"{_MODEL_SENTENCE[policy.model]}. This does not show that a campaign caused a deal.",
        "A touch counts only when it names the same person as the deal.",
        "Touches without consent at the time, or with consent later withdrawn, are left out.",
        "Whether a deal would have closed anyway is not measured.",
    ]
    if api_reported_won:
        limitations.append(
            f"{api_reported_won} won deal{'s' if api_reported_won != 1 else ''} "
            "came from the API, not a signed source."
        )
    ordered_rows = sorted(rows.values(), key=lambda r: (-r.revenue_minor, r.campaign_urn, r.currency))
    return AttributionRun(
        version=ENGINE_VERSION,
        model=policy.model,
        window_days=policy.window_days,
        as_of=_iso(as_of) or "",
        mode="descriptive_attribution",
        incrementality="not_measured",
        rows=ordered_rows,
        outcomes=evidence,
        totals=counts,
        revenue={k: dict(v) for k, v in sorted(revenue.items())},
        reach={k: len(v) for k, v in sorted(reach_sets.items())},
        limitations=limitations,
    )


def run_to_dict(run: AttributionRun) -> dict:
    return asdict(run)


# ---------------------------------------------------------------- reconcile


@dataclass
class ReconciliationIssue:
    code: str
    entity_id: str
    message: str


def reconcile(
    run: dict, *, outcomes: list[Outcome], touches: list[Touch]
) -> list[ReconciliationIssue]:
    """Re-check a stored run (as its JSON dict) against the ledgers it was
    computed from. A row must total exactly the won outcomes it names, and
    every outcome and touch it names must still exist."""
    by_id = {o.id: o for o in outcomes}
    touch_ids = {t.id for t in touches}
    issues: list[ReconciliationIssue] = []
    for row in run.get("rows", []):
        total = 0
        for oid in row.get("outcome_ids", []):
            o = by_id.get(oid)
            if o is None:
                issues.append(ReconciliationIssue(
                    "outcome_missing", row["campaign_urn"], f"row names missing outcome {oid}"))
            elif o.state == "won" and o.currency == row.get("currency") and o.value_minor is not None:
                total += o.value_minor
        if total != row.get("revenue_minor"):
            issues.append(ReconciliationIssue(
                "revenue_mismatch", row["campaign_urn"],
                f"row reports {row.get('revenue_minor')} but its outcomes total {total}"))
        for tid in row.get("touch_ids", []):
            if tid not in touch_ids:
                issues.append(ReconciliationIssue(
                    "touch_missing", row["campaign_urn"], f"row names missing touch {tid}"))
    return issues


# ------------------------------------------------------------------- cohorts

_Z = {0.9: 1.6448536269514722, 0.95: 1.959963984540054, 0.99: 2.5758293035489004}


@dataclass(frozen=True)
class CohortPolicy:
    minimum_sample: int = 30
    minimum_successes: int = 3
    confidence_level: float = 0.95
    maximum_interval_width: float = 0.3


@dataclass
class CohortGuard:
    sample: int
    successes: int
    rate: float | None
    lower: float | None
    upper: float | None
    status: Literal["eligible", "insufficient_sample", "insufficient_outcomes", "too_uncertain"]
    eligible_for_decision: bool
    descriptive_only: bool = True


def wilson(sample: int, successes: int, level: float) -> tuple[float, float] | None:
    if sample == 0:
        return None
    z = _Z[level]
    p = successes / sample
    z2 = z * z
    denom = 1 + z2 / sample
    centre = (p + z2 / (2 * sample)) / denom
    margin = (z / denom) * math.sqrt(p * (1 - p) / sample + z2 / (4 * sample * sample))
    return max(0.0, centre - margin), min(1.0, centre + margin)


def guard_cohort(sample: int, successes: int, policy: CohortPolicy = CohortPolicy()) -> CohortGuard:
    if sample < 0 or successes < 0 or successes > sample:
        raise ValueError("successes must be between 0 and sample")
    if policy.confidence_level not in _Z:
        raise ValueError("confidence_level must be 0.9, 0.95 or 0.99")
    interval = wilson(sample, successes, policy.confidence_level)
    failures = sample - successes
    if sample < policy.minimum_sample:
        status = "insufficient_sample"
    elif successes < policy.minimum_successes or failures < policy.minimum_successes:
        status = "insufficient_outcomes"
    elif interval is None or interval[1] - interval[0] > policy.maximum_interval_width:
        status = "too_uncertain"
    else:
        status = "eligible"
    return CohortGuard(
        sample=sample, successes=successes,
        rate=(successes / sample) if sample else None,
        lower=interval[0] if interval else None,
        upper=interval[1] if interval else None,
        status=status, eligible_for_decision=status == "eligible",
    )


# -------------------------------------------------------------------- proof

ProofStatus = Literal["not_proven", "insufficient_evidence", "proven"]


@dataclass
class CampaignProof:
    campaign_urn: str
    status: ProofStatus
    currency: str | None
    proven_revenue_minor: int
    counted_outcomes: int
    excluded_unsigned: int
    spend_minor: int | None
    return_on_spend: str | None
    conversion: CohortGuard | None
    run_as_of: str | None
    reasons: list[str] = field(default_factory=list)
    causal_claim_allowed: bool = False


REPORT_DAYS = 30


def reporting_period(as_of: datetime, days: int = REPORT_DAYS) -> tuple[datetime, datetime]:
    """Whole UTC days only. The daily ads table cannot support a partial day."""
    if not 1 <= days <= 3660:
        raise ValueError("invalid reporting period")
    end = _utc(as_of).replace(hour=0, minute=0, second=0, microsecond=0)
    return end - timedelta(days=days), end


def campaign_proof(
    *,
    campaign_urn: str,
    run: dict | None,
    policy: Policy,
    spend_minor: int | None,
    spend_currency: str = "USD",
    period: tuple[datetime, datetime] | None = None,
) -> CampaignProof:
    """Use the same interval for bookings and spend. Without spend or a
    period the overview still summarizes the complete attribution run."""
    if run is None:
        return CampaignProof(
            campaign_urn=campaign_urn, status="not_proven", currency=None,
            proven_revenue_minor=0, counted_outcomes=0, excluded_unsigned=0,
            spend_minor=spend_minor, return_on_spend=None, conversion=None,
            run_as_of=None, reasons=["no attribution run yet"],
        )
    if spend_minor is not None and period is None:
        period = reporting_period(datetime.fromisoformat(run["as_of"]))
    rows = [r for r in run.get("rows", []) if r.get("campaign_urn") == campaign_urn]
    row = next((r for r in rows if r.get("currency") == spend_currency), rows[0] if rows else None)
    reasons: list[str] = []
    currency = row["currency"] if row else None
    counted = excluded = revenue_minor = outside = 0
    if len(rows) > 1:
        reasons.append("other currencies excluded from this comparison")
    if currency and currency != spend_currency and spend_minor is not None:
        reasons.append("spend and credited revenue have different currencies")
    if row is not None:
        records = [e for e in run.get("outcomes", []) if e.get("campaign_urn") == campaign_urn
                   and e.get("currency") == currency and e.get("attributed") and e.get("state") == "won"]
        values = {e["outcome_id"]: e for e in records}
        ids = row.get("outcome_ids", [])
        complete = (len(values) == len(records) == len(ids) == row["won_outcomes"]
                    and set(ids) == set(values)
                    and all(type(e.get("value_minor")) is int and e["value_minor"] >= 0 for e in records)
                    and sum(e["value_minor"] for e in records) == row["revenue_minor"])
        if not complete:
            reasons.append("inconsistent outcome evidence, rerun attribution")
        else:
            for oid in ids:
                ev = values[oid]
                if period:
                    stamp = ev.get("closed_at") or next(
                        (step.get("at") for step in ev.get("chain", []) if step.get("kind") == "outcome"), None)
                    try:
                        closed = _utc(datetime.fromisoformat(stamp))
                    except (TypeError, ValueError):
                        reasons.append("missing close date, rerun attribution")
                        counted = revenue_minor = 0
                        break
                    if not period[0] <= closed < period[1]:
                        outside += 1
                        continue
                if policy.require_signed_source and ev.get("evidence_level") != "signed_source":
                    excluded += 1
                    continue
                counted += 1
                revenue_minor += ev["value_minor"]
    if excluded:
        reasons.append(f"{excluded} unsigned outcomes excluded")
    if outside:
        reasons.append(f"{outside} outcomes outside the reporting period")
    if counted == 0:
        status: ProofStatus = "not_proven"
        reasons.append("no closed revenue credited to this campaign")
    elif counted < policy.min_outcomes_for_proof:
        status = "insufficient_evidence"
        reasons.append(f"{counted} of {policy.min_outcomes_for_proof} closed deals needed")
    else:
        status = "proven"
    ros: str | None = None
    if status == "proven" and spend_minor and spend_minor > 0 and currency == spend_currency:
        ros = str((Decimal(revenue_minor) / Decimal(spend_minor)).quantize(Decimal("0.01"), ROUND_HALF_UP))
    reach = int(run.get("reach", {}).get(campaign_urn, 0))
    # Lifetime reach cannot be a denominator for a period limited numerator.
    conversion = guard_cohort(reach, min(counted, reach)) if reach and period is None else None
    return CampaignProof(
        campaign_urn=campaign_urn, status=status, currency=currency,
        proven_revenue_minor=revenue_minor, counted_outcomes=counted,
        excluded_unsigned=excluded, spend_minor=spend_minor, return_on_spend=ros,
        conversion=conversion, run_as_of=run.get("as_of"), reasons=reasons,
    )


# --------------------------------------------------------------- conversions

Destination = Literal["google_ads", "meta_ads"]
DESTINATIONS: tuple[str, ...] = ("google_ads", "meta_ads")


@dataclass
class ConversionDecision:
    destination: Destination
    state: Literal["blocked", "preview", "approved"]
    blocked_reasons: list[str]
    idempotency_key: str
    payload_preview: dict


def evaluate_conversion(
    *,
    outcome: Outcome,
    evidence: dict | None,
    conversion_consent: Consent | None,
    policy: Policy,
    destination: Destination,
    approved_by: str | None = None,
) -> ConversionDecision:
    """May this closed deal be sent back to an ad platform as an offline
    conversion? Every missing prerequisite is a named block; the default
    policy blocks everything (the kill switch starts engaged)."""
    reasons: list[str] = []
    if not policy.deliveries_enabled:
        reasons.append("kill_switch_engaged")
    if outcome.state != "won":
        reasons.append("outcome_not_won")
    if conversion_consent is None or conversion_consent.state != "granted":
        reasons.append("conversion_consent_missing")
    if evidence is None or not evidence.get("attributed"):
        reasons.append("evidence_missing")
    if policy.require_signed_source and outcome.evidence_level != "signed_source":
        reasons.append("source_not_signed")
    if outcome.not_creditable or outcome.value_minor is None or outcome.currency is None:
        reasons.append("not_creditable")
    key = stable_hash(["conversion", destination, outcome.source, outcome.source_ref, outcome.id,
                       outcome.value_minor, outcome.currency])
    payload = {
        # No subject, email, phone or name: a reference, a value, a time.
        "outcome_ref": outcome.source_ref,
        "value_minor": outcome.value_minor,
        "currency": outcome.currency,
        "occurred_at": _iso(outcome.closed_at or outcome.observed_at),
        "consent_policy_version": conversion_consent.policy_version if conversion_consent else None,
    }
    if reasons:
        state: Literal["blocked", "preview", "approved"] = "blocked"
    elif policy.require_approval and not approved_by:
        state = "preview"
    else:
        state = "approved"
    return ConversionDecision(
        destination=destination, state=state, blocked_reasons=reasons,
        idempotency_key=key, payload_preview=payload,
    )
