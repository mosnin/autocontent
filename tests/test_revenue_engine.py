"""The revenue-proof engine, without a database.

Every rule that decides what counts as proof lives in pure functions, so
these tests pin them directly: consent at the time of the touch and still in
force, the attribution window, deterministic identity, append-only outcomes,
per-currency totals, reconciliation, cohort guards, campaign proof and the
fail-closed conversion policy.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from marketer.revenue import engine
from marketer.revenue.capture import apply_capture_policy
from marketer.revenue.contracts import (
    Consent,
    Outcome,
    Policy,
    Touch,
    campaign_channel,
    format_urn,
    parse_urn,
    subject_problem,
)
from marketer.revenue.sources import ScalarSource, SourceRefused

T0 = datetime(2026, 11, 1, tzinfo=UTC)
PERSON = "urn:admetos:scalar:contact:c1"
OTHER = "urn:admetos:scalar:contact:c2"
ADS = "urn:admetos:marketer:ad_campaign:11111111-1111-1111-1111-111111111111"
PRESS = "urn:admetos:marketer:article:22222222-2222-2222-2222-222222222222"
DEAL = "urn:admetos:scalar:deal:d1"


def consent(subject=PERSON, purpose="attribution", state="granted", at=T0, cid="cons1"):
    return Consent(id=cid, subject=subject, purpose=purpose, state=state,
                   captured_at=at, policy_version="privacy-2026-10")


def touch(tid, campaign=ADS, subject=PERSON, at=T0 + timedelta(days=1)):
    return Touch(id=tid, subject=subject, campaign_urn=campaign,
                 channel=campaign_channel(campaign), occurred_at=at)


def outcome(oid="o1", state="won", value=250_000, subject=PERSON, ref=DEAL,
            closed=T0 + timedelta(days=5), observed=None, level="signed_source", currency="USD"):
    return Outcome(id=oid, source="scalar", source_ref=ref, subject=subject, state=state,
                   value_minor=value, currency=currency, closed_at=closed,
                   observed_at=observed or closed, evidence_level=level)


DEFAULT_POLICY = Policy()


def run(touches, outcomes, consents, policy=DEFAULT_POLICY, as_of=T0 + timedelta(days=10)):
    return engine.attribute(touches=touches, outcomes=outcomes, consents=consents,
                            policy=policy, as_of=as_of)


# ----------------------------------------------------------------- names


def test_urns_follow_the_shared_model():
    assert parse_urn(DEAL).kind == "deal"
    assert parse_urn("urn:admetos:app:scalar") is None  # an audience, not an object
    assert format_urn("marketer", "ad_campaign", "x1") == "urn:admetos:marketer:ad_campaign:x1"
    assert campaign_channel(ADS) == "ads"
    assert campaign_channel(PRESS) == "press"
    assert campaign_channel("urn:admetos:scalar:deal:d1") is None
    assert campaign_channel("urn:admetos:marketer:niche:x") is None


@pytest.mark.parametrize("bad", [
    "ada@example.com", "+1 (415) 555-0100", "4155550100", "Ada Lovelace", "",
])
def test_subjects_refuse_raw_personal_data(bad):
    assert subject_problem(bad) is not None


def test_subjects_accept_opaque_handles():
    assert subject_problem(PERSON) is None
    assert subject_problem("sha256:" + "a" * 64) is None


# ----------------------------------------------------------- attribution


def test_won_deal_is_credited_with_its_full_evidence_chain():
    r = run([touch("t1")], [outcome()], [consent()])
    assert r.totals["won"] == 1 and r.totals["attributed"] == 1
    assert r.revenue == {"USD": {"won_minor": 250_000, "attributed_minor": 250_000}}
    [row] = r.rows
    assert (row.campaign_urn, row.revenue_minor, row.signed_outcomes) == (ADS, 250_000, 1)
    ev = r.outcomes[0]
    assert ev.attributed and ev.campaign_urn == ADS
    assert [s.kind for s in ev.chain] == ["outcome", "identity", "consent", "touch", "credit"]
    assert r.mode == "descriptive_attribution" and r.incrementality == "not_measured"
    assert any("does not show that a campaign caused" in x for x in r.limitations)


def test_touch_without_consent_at_the_time_is_excluded():
    late = consent(at=T0 + timedelta(days=2))  # granted after the touch
    r = run([touch("t1")], [outcome()], [late])
    assert r.totals["attributed"] == 0
    assert r.outcomes[0].reason == "consent_missing"
    assert r.rows == []


def test_consent_withdrawn_later_removes_the_credit():
    revoked = consent(state="revoked", at=T0 + timedelta(days=7), cid="cons2")
    r = run([touch("t1")], [outcome()], [consent(), revoked])
    assert r.outcomes[0].reason == "consent_withdrawn"
    assert r.totals["attributed"] == 0


def test_touch_outside_the_window_is_not_credited():
    old = touch("t1", at=T0 - timedelta(days=60))
    r = run([old], [outcome()], [consent(at=T0 - timedelta(days=90))])
    assert r.outcomes[0].reason == "no_touch_in_window"


def test_identity_is_deterministic_only():
    r = run([touch("t1", subject=OTHER)], [outcome()],
            [consent(), consent(subject=OTHER, cid="c-other")])
    assert r.outcomes[0].reason == "no_touch_for_subject"
    r = run([touch("t1")], [outcome(subject=None)], [consent()])
    assert r.outcomes[0].reason == "no_identity"


def test_last_and_first_eligible_touch_models():
    touches = [touch("t1", campaign=PRESS, at=T0 + timedelta(days=1)),
               touch("t2", campaign=ADS, at=T0 + timedelta(days=3))]
    last = run(touches, [outcome()], [consent()])
    first = run(touches, [outcome()], [consent()], policy=Policy(model="first_eligible_touch"))
    assert last.rows[0].campaign_urn == ADS
    assert first.rows[0].campaign_urn == PRESS
    assert last.outcomes[0].eligible_touch_ids == ["t1", "t2"]


def test_outcomes_are_append_only_and_the_newest_report_wins():
    opened = outcome(oid="o1", state="open", value=0, observed=T0 + timedelta(days=2))
    won = outcome(oid="o2", state="won", observed=T0 + timedelta(days=5))
    r = run([touch("t1")], [won, opened], [consent()])
    assert r.totals["outcomes"] == 1 and r.totals["won"] == 1
    lost_later = outcome(oid="o3", state="lost", value=0, observed=T0 + timedelta(days=6))
    r = run([touch("t1")], [opened, won, lost_later], [consent()])
    assert r.totals["won"] == 0 and r.rows == []


def test_currencies_are_never_summed_together():
    usd = outcome(oid="o1", ref="urn:admetos:scalar:deal:d1", value=100_00)
    eur = outcome(oid="o2", ref="urn:admetos:scalar:deal:d2", value=300_00, currency="EUR")
    r = run([touch("t1")], [usd, eur], [consent()])
    assert r.revenue["USD"]["attributed_minor"] == 100_00
    assert r.revenue["EUR"]["attributed_minor"] == 300_00
    assert {(row.currency, row.revenue_minor) for row in r.rows} == {("USD", 100_00), ("EUR", 300_00)}


def test_unsigned_outcomes_are_named_in_the_limitations():
    r = run([touch("t1")], [outcome(level="api_reported")], [consent()])
    assert any("came from the API" in x for x in r.limitations)


def test_runs_are_reproducible():
    args = ([touch("t1"), touch("t2", campaign=PRESS)], [outcome()], [consent()])
    a = engine.run_to_dict(run(*args))
    b = engine.run_to_dict(run(*args))
    assert engine.stable_hash(a) == engine.stable_hash(b)


# -------------------------------------------------------------- reconcile


def test_reconcile_catches_inflated_or_orphaned_rows():
    touches, outcomes = [touch("t1")], [outcome()]
    stored = engine.run_to_dict(run(touches, outcomes, [consent()]))
    assert engine.reconcile(stored, outcomes=outcomes, touches=touches) == []
    stored["rows"][0]["revenue_minor"] += 1
    stored["rows"][0]["touch_ids"].append("t-missing")
    codes = {i.code for i in engine.reconcile(stored, outcomes=outcomes, touches=touches)}
    assert codes == {"revenue_mismatch", "touch_missing"}


# ----------------------------------------------------------------- cohorts


def test_cohort_guard_refuses_small_or_uncertain_samples():
    assert engine.guard_cohort(5, 2).status == "insufficient_sample"
    assert engine.guard_cohort(40, 1).status == "insufficient_outcomes"
    g = engine.guard_cohort(400, 80)
    assert g.status == "eligible" and g.eligible_for_decision
    assert 0.16 < g.lower < 0.2 < g.upper < 0.25
    with pytest.raises(ValueError):
        engine.guard_cohort(3, 4)


# ------------------------------------------------------------------- proof


def _deals(n, level="signed_source"):
    return [outcome(oid=f"o{i}", ref=f"urn:admetos:scalar:deal:d{i}", value=100_00, level=level)
            for i in range(n)]


def test_proof_needs_enough_signed_closed_deals():
    policy = Policy(min_outcomes_for_proof=3)
    stored = engine.run_to_dict(run([touch("t1")], _deals(2), [consent()]))
    p = engine.campaign_proof(campaign_urn=ADS, run=stored, policy=policy, spend_minor=50_00)
    assert p.status == "insufficient_evidence" and p.proven_revenue_minor == 200_00
    assert p.return_on_spend is None
    stored = engine.run_to_dict(run([touch("t1")], _deals(3), [consent()]))
    p = engine.campaign_proof(campaign_urn=ADS, run=stored, policy=policy, spend_minor=50_00)
    assert p.status == "proven" and p.return_on_spend == "6.00"
    assert p.causal_claim_allowed is False


def test_proof_ignores_unsigned_deals_unless_the_policy_allows_them():
    stored = engine.run_to_dict(run([touch("t1")], _deals(3, "api_reported"), [consent()]))
    strict = engine.campaign_proof(campaign_urn=ADS, run=stored, policy=Policy(), spend_minor=None)
    assert strict.status == "not_proven" and strict.proven_revenue_minor == 0
    assert strict.excluded_unsigned == 3
    loose = engine.campaign_proof(campaign_urn=ADS, run=stored,
                                  policy=Policy(require_signed_source=False), spend_minor=None)
    assert loose.status == "proven" and loose.proven_revenue_minor == 300_00


def test_no_run_means_not_proven():
    p = engine.campaign_proof(campaign_urn=ADS, run=None, policy=Policy(), spend_minor=10)
    assert p.status == "not_proven" and p.reasons == ["no attribution run yet"]


# ------------------------------------------------------------- conversions


def test_default_policy_blocks_every_conversion():
    o = outcome()
    d = engine.evaluate_conversion(
        outcome=o, evidence={"attributed": True},
        conversion_consent=consent(purpose="conversion_feedback"),
        policy=Policy(), destination="meta_ads",
    )
    assert d.state == "blocked" and d.blocked_reasons == ["kill_switch_engaged"]
    assert "subject" not in d.payload_preview and o.subject not in json.dumps(d.payload_preview)


def test_conversion_needs_consent_evidence_and_a_person():
    on = Policy(deliveries_enabled=True)
    d = engine.evaluate_conversion(outcome=outcome(level="api_reported"), evidence=None,
                                   conversion_consent=None, policy=on, destination="google_ads")
    assert set(d.blocked_reasons) == {"conversion_consent_missing", "evidence_missing", "source_not_signed"}
    args = {"outcome": outcome(), "evidence": {"attributed": True},
                "conversion_consent": consent(purpose="conversion_feedback"), "policy": on,
                "destination": "google_ads"}
    assert engine.evaluate_conversion(**args).state == "preview"
    approved = engine.evaluate_conversion(**args, approved_by="owner@example.com")
    assert approved.state == "approved"
    assert approved.idempotency_key == engine.evaluate_conversion(**args).idempotency_key
    other = engine.evaluate_conversion(**{**args, "destination": "meta_ads"})
    assert other.idempotency_key != approved.idempotency_key
    assert engine.evaluate_conversion(**{**args, "outcome": replace(outcome(), state="lost")}).state == "blocked"


# ----------------------------------------------------------------- capture


def test_capture_policy_keeps_only_allowlisted_campaign_fields():
    kept, decisions = apply_capture_policy({
        "utm_source": "google", "utm_campaign": "spring", "email": "a@b.co",
        "utm_term": "call +1 415 555 0100", "landing_path": "sk-abcdefghijklmnopqrstuv",
        "favorite": "blue",
    }, consent_granted=True)
    assert kept == {"utm_source": "google", "utm_campaign": "spring",
                    "utm_term": "call [REDACTED_PHONE]"}
    by = {d.field: d.reason for d in decisions}
    assert by["email"] == "sensitive_field_name"
    assert by["landing_path"] == "secret_detected"
    assert by["favorite"] == "field_not_allowlisted"
    kept, _ = apply_capture_policy({"utm_source": "google"}, consent_granted=False)
    assert kept == {}


# ------------------------------------------------------------ scalar source


def _signed(env: dict, secret="whsec_test", t=1_800_000_000):
    body = json.dumps(env).encode()
    sig = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return body, f"t={t},v1={sig}", t


def _deal_event(**data):
    """The shape Scalar publishes (tests/test_scalar_contract.py pins it)."""
    return {
        "specversion": "1.0", "id": "evt_1", "source": "adm://scalar",
        "type": "com.admetos.scalar.deal.won", "time": "2026-11-20T10:00:00Z",
        "subject": DEAL, "orgid": "org_1", "actortype": "system", "actorid": "scalar",
        "datacontenttype": "application/json",
        "data": {
            "object": {"is": "work", "title": "Acme renewal", "state": "done"},
            "links": [{"urn": PERSON, "rel": "about", "is": "person", "title": "Ada"}],
            "amount": 480_000, "currency": "USD", **data,
        },
    }


def test_scalar_source_accepts_a_signed_deal_event():
    body, sig, t = _signed(_deal_event())
    out = ScalarSource().parse(body, sig, ["old", "whsec_test"], now=t + 10)
    assert (out.source_ref, out.subject, out.state, out.value_minor) == (DEAL, PERSON, "won", 480_000)
    assert out.evidence_level == "signed_source" and out.org_id == "org_1"
    assert out.title == "Acme renewal" and out.not_creditable is None


def test_scalar_source_fails_closed():
    body, sig, t = _signed(_deal_event())
    with pytest.raises(SourceRefused) as e:
        ScalarSource().parse(body, sig, [], now=t)
    assert e.value.status == 401  # no subscription secret for the org: nothing verifies
    for bad_sig, now in ((sig, t + 301), (sig.replace("v1=", "v1=0"), t), (None, t)):
        with pytest.raises(SourceRefused) as e:
            ScalarSource().parse(body, bad_sig, ["whsec_test"], now=now)
        assert e.value.status == 401
    env = _deal_event()
    env["subject"] = "urn:admetos:scalar:contact:c1"
    body, sig, t = _signed(env)
    with pytest.raises(SourceRefused) as e:
        ScalarSource().parse(body, sig, ["whsec_test"], now=t)
    assert e.value.status == 422
    for bad in ({"amount": 12.5}, {"amount": -1}, {"currency": "usd"}):
        body, sig, t = _signed(_deal_event(**bad))
        with pytest.raises(SourceRefused):
            ScalarSource().parse(body, sig, ["whsec_test"], now=t)


def test_a_won_deal_without_a_value_is_never_credited():
    t0 = datetime(2026, 11, 1, tzinfo=UTC)
    o = Outcome(id="o1", source="scalar", source_ref=DEAL, subject=PERSON, state="won",
                value_minor=None, currency=None, closed_at=t0, observed_at=t0,
                evidence_level="signed_source", not_creditable="no_amount")
    touch = Touch(id="t1", subject=PERSON, campaign_urn=ADS, channel="ads",
                  occurred_at=t0 - timedelta(days=2))
    consent = Consent(id="c1", subject=PERSON, purpose="attribution", state="granted",
                      captured_at=t0 - timedelta(days=9), policy_version="v1")
    run = engine.attribute(touches=[touch], outcomes=[o], consents=[consent],
                           policy=Policy(), as_of=t0 + timedelta(days=1))
    [ev] = run.outcomes
    assert ev.reason == "not_creditable" and not ev.attributed
    assert ev.not_creditable == "no_amount" and run.rows == [] and run.revenue == {}
    assert run.totals["won"] == 1 and run.totals["unattributed"] == 1
    d = engine.evaluate_conversion(outcome=o, evidence=None, conversion_consent=None,
                                   policy=Policy(deliveries_enabled=True), destination="google_ads")
    assert "not_creditable" in d.blocked_reasons and d.state == "blocked"


@pytest.mark.parametrize(("day", "expected"), [(4, 0), (5, 1250000), (6, 750000), (7, 0), (8, 0)])
def test_replay_is_independent_of_delivery_order_and_duplicates(day, expected):
    from itertools import permutations

    observations = [
        outcome("win", value=1250000),
        outcome("correct", value=750000, observed=T0 + timedelta(days=6)),
        outcome("reopen", state="open", value=None, currency=None, closed=None,
                observed=T0 + timedelta(days=7)),
        outcome("lose", state="lost", closed=T0 + timedelta(days=8)),
    ]
    for order in permutations(observations):
        result = run([touch("t1")], [*order, observations[0]], [consent()], as_of=T0 + timedelta(days=day))
        assert result.revenue.get("USD", {}).get("attributed_minor", 0) == expected
        assert len(result.outcomes) == int(day >= 5)


def test_conflicting_revisions_never_credit_a_win():
    a, b = outcome("a"), outcome("b", value=1)
    for records in ([a, b, a], [b, a, b]):
        result = run([touch("t")], records, [consent()])
        assert result.outcomes[0].reason == "conflicting_revision"
        assert not result.rows
    final = outcome("c", observed=T0 + timedelta(days=6))
    assert engine.latest_outcomes([a, final, b]) == [final]


def test_revenue_and_spend_use_the_same_completed_utc_days():
    deals = [outcome(str(i), value=100000, ref=DEAL + str(i)) for i in range(3)]
    for day, count, ratio in [(5, 0, None), (6, 3, "3.00"), (35, 3, "3.00"), (36, 0, None)]:
        stored = engine.run_to_dict(run([touch("t")], deals, [consent()], policy=Policy(window_days=7),
                                        as_of=T0 + timedelta(days=day, hours=12)))
        proof = engine.campaign_proof(campaign_urn=ADS, run=stored, policy=Policy(window_days=7),
                                      spend_minor=100000)
        assert proof.counted_outcomes == count
        assert proof.proven_revenue_minor == count * 100000
        assert proof.return_on_spend == ratio
        assert proof.conversion is None


def test_corrections_keep_the_original_close_period():
    old = outcome("before")
    corrected = outcome("after", value=2000, observed=T0 + timedelta(days=42))
    stored = engine.run_to_dict(run([touch("t")], [old, corrected], [consent()], as_of=T0 + timedelta(days=43)))
    assert stored["revenue"]["USD"]["attributed_minor"] == 2000
    proof = engine.campaign_proof(campaign_urn=ADS, run=stored, policy=Policy(), spend_minor=100)
    assert not proof.counted_outcomes and proof.return_on_spend is None


@pytest.mark.parametrize("currency", ["EUR", "USD"])
def test_no_ratio_for_inconsistent_evidence_or_mismatched_currency(currency):
    stored = engine.run_to_dict(run([touch("t")], [outcome(currency=currency)], [consent()]))
    if currency == "USD":
        stored["rows"][0]["revenue_minor"] += 1
    proof = engine.campaign_proof(campaign_urn=ADS, run=stored, policy=Policy(), spend_minor=1)
    assert proof.return_on_spend is None
    if currency == "USD":
        assert proof.status == "not_proven" and not proof.counted_outcomes
    else:
        assert proof.currency == "EUR"


def test_rewon_deal_at_same_price_requires_its_own_decision():
    args = {"destination": "google_ads", "policy": Policy(deliveries_enabled=True),
                "evidence": {"attributed": True}, "conversion_consent": consent(purpose="conversion_feedback")}
    first = engine.evaluate_conversion(outcome=outcome("v1"), **args)
    second = engine.evaluate_conversion(outcome=outcome("v2", closed=T0 + timedelta(days=8)), **args)
    assert first.idempotency_key != second.idempotency_key


@pytest.mark.parametrize("state", ["denied", "revoked"])
def test_permission_ties_never_grant_attribution(state):
    grant = consent(cid="zz")
    refusal = consent(cid="aa", state=state)
    for order in ([grant, refusal], [refusal, grant]):
        assert engine.consent_at(order, PERSON, "attribution", T0) == refusal
        assert not run([touch("t1")], [outcome()], order).rows
