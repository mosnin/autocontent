"""Current deal evidence for creative reviews. No audience export or ad mutations."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from . import engine
from .contracts import Consent, Outcome, Policy, Touch

EXPERIMENTS = {
    "price": "Test a version showing what the price includes. Keep the offer and audience fixed.",
    "trust": "Test a verified customer example in place of the main claim.",
    "timing": "Test copy that sets out the setup time and first milestone.",
    "product": "Test an accurate demonstration of the capability buyers ask about.",
    "authority": "Test a version with a short business case a buyer can share internally.",
    "other": "Review the underlying objection in Scalar before drafting a new version.",
}
SEGMENTS = ("unreviewed", "disqualified", "pending", "late", "qualified", "won")


def booking_evidence(
    touches: list[Touch],
    outcomes: list[Outcome],
    consents: list[Consent],
    *,
    campaign: str,
    policy: Policy,
    now: datetime,
) -> dict[tuple[str, str, str], Outcome]:
    """Key by the exact deal, buyer and credited touch. A campaign match alone is insufficient."""
    by_person = defaultdict(list)
    permissions = defaultdict(list)
    deals = defaultdict(list)
    for touch in touches:
        by_person[touch.subject].append(touch)
    for grant in consents:
        permissions[grant.subject].append(grant)
    for deal in engine.latest_outcomes(
        o for o in outcomes if o.source == "scalar" and o.observed_at <= now
    ):
        if (
            deal.evidence_level == "signed_source"
            and deal.subject
            and deal.state == "won"
            and deal.closed_at
            and deal.closed_at <= deal.observed_at
        ):
            deals[deal.subject].append(deal)
    result = {}
    for subject, current in deals.items():
        if subject not in by_person:
            continue
        run = engine.attribute(
            touches=by_person[subject],
            outcomes=current,
            consents=permissions[subject],
            policy=policy,
            as_of=now,
        )
        index = {o.id: o for o in current}
        for row in run.rows:
            if row.campaign_urn != campaign:
                continue
            for oid, tid in zip(row.outcome_ids, row.touch_ids, strict=True):
                outcome = index[oid]
                result[outcome.source_ref, subject, tid] = outcome
    return result


def recurring(rows: list[dict]) -> list[dict]:
    groups = defaultdict(set)
    for row in rows:
        if row["objection"]:
            groups[row["objection"]].add(row["contact"])
    return sorted(
        (
            {"objection": name, "buyers": len(buyers)}
            for name, buyers in groups.items()
            if len(buyers) >= 2
        ),
        key=lambda r: (-r["buyers"], r["objection"]),
    )


def summarize(
    refs: list[dict],
    responses: list[dict],
    credits: dict[tuple[str, str, str], Outcome],
    *,
    start: datetime,
    end: datetime,
    days: int,
    policy: Policy,
) -> tuple[list[dict], list[dict]]:
    """A buyer counts once per version, at the strongest current result across their responses."""
    window = timedelta(days=days)
    mature = []
    versions = defaultdict(list)
    maturing = Counter()
    exposure = defaultdict(set)
    for row in responses:
        ref = row["reference"]
        if row["occurred_at"] >= end:
            maturing[ref] += 1
        elif row["occurred_at"] >= start:
            versions[ref].append(row)
            mature.append(row)
            exposure[row["contact"]].add(ref)

    results = []
    for ref in refs:
        key = ref["reference"]
        cohort = versions[key]
        first = {}
        for item in cohort:
            person = item["contact"]
            first[person] = min(item["occurred_at"], first.get(person, item["occurred_at"]))
        states = {}
        counts = Counter()
        booked = Counter()
        buyers_won = set()
        within = 0
        mixed = False
        for item in cohort:
            buyer = item["contact"]
            segment = item["decision"] or "received"
            if segment == "received":
                segment = "unreviewed"
            if segment == "qualified" and not (
                item["qualified_at"]
                and item["occurred_at"] <= item["qualified_at"] < item["occurred_at"] + window
            ):
                segment = "late"
            counts[segment] += 1
            deal = credits.get((item["deal"], buyer, str(item["touch_id"])))
            if deal and deal.closed_at and deal.value_minor is not None and deal.currency:
                booked[deal.currency] += deal.value_minor
                if deal.value_minor > 0:
                    segment = "won"
                    if deal.closed_at < first[buyer] + window:
                        if deal.currency == "USD":
                            within += deal.value_minor
                            buyers_won.add(buyer)
                        else:
                            mixed = True
            states[buyer] = max(states.get(buyer, 0), SEGMENTS.index(segment))

        n = len(states)
        guard = engine.guard_cohort(n, len(buyers_won))
        gate = guard.status
        if ref["issued_at"] > start:
            gate = "partial_tracking"
        elif mixed:
            gate = "multiple_currencies"
        elif any(len(exposure[b]) > 1 for b in states):
            gate = "shared_buyers"
        elif guard.eligible_for_decision and len(buyers_won) < policy.min_outcomes_for_proof:
            gate = "policy_minimum"
        patterns = recurring(cohort)
        segments = Counter(SEGMENTS[i] for i in states.values())
        results.append(
            {
                **ref,
                "responses": len(cohort),
                "maturing": maturing[key],
                "qualified": counts["qualified"],
                "late": counts["late"],
                "disqualified": counts["disqualified"],
                "objections": sum(bool(r["objection"]) for r in cohort),
                "buyers": n,
                "segments": {k: segments[k] for k in SEGMENTS},
                "booked_minor": dict(sorted(booked.items())),
                "early_won_buyers": len(buyers_won),
                "early_usd_cents": within,
                "per_buyer_cents": int(
                    (Decimal(within) / n).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                )
                if n and not mixed
                else None,
                "rate_low": guard.lower,
                "rate_high": guard.upper,
                "gate": gate,
                "recurring": patterns,
                "experiment": EXPERIMENTS.get(patterns[0]["objection"]) if patterns else None,
            }
        )
    return results, recurring(mature)


def compare(rows: list[dict], *, measured: bool) -> dict:
    """Suggest one controlled retest only if both measures favor the same version."""
    eligible = [r for r in rows if r["gate"] == "eligible"]
    if not measured:
        return {"status": "incomplete_spend"}
    if len(eligible) < 2:
        return {"status": "insufficient_evidence"}
    ordered = sorted(
        eligible, key=lambda r: Fraction(r["early_usd_cents"], r["buyers"]), reverse=True
    )
    best, second = ordered[:2]
    if best["early_usd_cents"] * second["buyers"] == second["early_usd_cents"] * best["buyers"]:
        return {"status": "tied_value"}
    if best["rate_low"] <= max(r["rate_high"] for r in ordered[1:]):
        return {"status": "uncertain_rates"}
    return {
        "status": "retest",
        "reference": best["reference"],
        "control": second["reference"],
        "eligible_versions": len(eligible),
    }
