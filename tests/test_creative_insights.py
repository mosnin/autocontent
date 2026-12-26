"""Only a current deal on the exact credited response can inform a retest."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from marketer.revenue import creative_insights as ci
from marketer.revenue import engine
from marketer.revenue.contracts import Consent, Outcome, Policy, Touch

START = datetime(2026, 5, 1, tzinfo=UTC)
END = START + timedelta(days=30)
NOW = END + timedelta(days=7)
DAY = timedelta(days=1)
CAMPAIGN = "urn:admetos:marketer:ad_campaign:one"
POLICY = Policy()
GRANT = Consent("permission", "buyer", "attribution", "granted", START, "v1")
TOUCH = Touch("one", "buyer", CAMPAIGN, "ads", START + DAY)
WON = Outcome(
    "won",
    "scalar",
    "deal",
    "buyer",
    "won",
    10025,
    "USD",
    START + 4 * DAY,
    START + 4 * DAY,
    "signed_source",
)
KEY = ("deal", "buyer", "one")
REF = {"reference": "v1", "issued_at": START, "label": "Creative A"}
RESPONSE = {
    "reference": "v1",
    "deal": "deal",
    "contact": "buyer",
    "touch_id": "one",
    "occurred_at": START + DAY,
    "decision": "qualified",
    "qualified_at": START + 2 * DAY,
    "objection": "price",
}


def credits(rows=(WON,), touches=(TOUCH,), grants=(GRANT,), policy=POLICY):
    return ci.booking_evidence(
        list(touches), list(rows), list(grants), campaign=CAMPAIGN, policy=policy, now=NOW
    )


def summarize(rows, evidence=None, refs=(REF,), policy=POLICY):
    return ci.summarize(
        list(refs), rows, evidence or {}, start=START, end=END, days=7, policy=policy
    )


@pytest.mark.parametrize(
    "change",
    [
        {"state": "open"},
        {"state": "lost"},
        {"evidence_level": "api_reported"},
        {"value_minor": None},
        {"not_creditable": "no_amount"},
        {"closed_at": None},
        {"closed_at": START},
        {"closed_at": NOW},
        {"subject": "other"},
    ],
)
def test_newer_revision_can_remove_credit(change):
    latest = replace(WON, id="updated", observed_at=START + 5 * DAY, **change)
    assert not credits([latest, WON])


def test_correction_uses_current_amount_and_ties_withhold():
    revised = replace(WON, id="new", value_minor=15000, observed_at=START + 5 * DAY)
    assert credits([revised, WON])[KEY].value_minor == 15000
    assert not credits([revised, WON, replace(revised, id="duplicate")])
    assert credits([WON, replace(revised, observed_at=NOW + DAY)])[KEY] == WON
    assert not credits([replace(WON, source="api")])


@pytest.mark.parametrize("state", ["revoked", "denied"])
def test_new_permission_does_not_reinstate_an_earlier_response(state):
    grants = [
        GRANT,
        replace(GRANT, id="r", state=state, captured_at=START + 2 * DAY),
        replace(GRANT, id="g", captured_at=START + 3 * DAY),
    ]
    assert credits(grants=grants) == {}
    run = engine.attribute(
        touches=[TOUCH], outcomes=[WON], consents=grants, policy=POLICY, as_of=NOW
    )
    assert run.outcomes[0].reason == "consent_withdrawn"
    fresh = replace(TOUCH, id="two", occurred_at=START + 3 * DAY)
    assert list(credits(touches=[TOUCH, fresh], grants=grants)) == [("deal", "buyer", "two")]


def test_candidate_must_be_the_exact_credited_touch_even_in_the_same_campaign():
    later = replace(TOUCH, id="two", occurred_at=START + 2 * DAY)
    assert KEY not in credits(touches=[TOUCH, later])
    assert KEY in credits(touches=[TOUCH, later], policy=Policy(model="first_eligible_touch"))
    assert not credits(touches=[TOUCH, replace(later, campaign_urn="elsewhere")])
    assert not credits(policy=Policy(window_days=1))
    assert not credits(grants=[])
    assert not credits(grants=[replace(GRANT, purpose="conversion_feedback")])


@pytest.mark.parametrize("name", ["contact", "deal", "touch_id"])
def test_no_fallback_to_matching_just_two_identifiers(name):
    [result], _ = summarize([{**RESPONSE, name: "other"}], credits())
    assert result["booked_minor"] == {}
    assert result["early_won_buyers"] == 0


@pytest.mark.parametrize(
    ("review", "segment"),
    [
        ({"decision": "received"}, "unreviewed"),
        ({"decision": None}, "unreviewed"),
        ({"decision": "pending"}, "pending"),
        ({"decision": "disqualified"}, "disqualified"),
        ({"qualified_at": START + 8 * DAY}, "late"),
        ({"qualified_at": START + 8 * DAY - timedelta(milliseconds=1)}, "qualified"),
    ],
)
def test_buyer_segments(review, segment):
    [row], _ = summarize([{**RESPONSE, **review}])
    assert row["segments"][segment] == 1 and sum(row["segments"].values()) == 1


def test_repeated_contacts_cannot_inflate_buyer_or_objection_counts():
    rows = [RESPONSE, {**RESPONSE, "deal": "other", "touch_id": "b", "decision": "pending"}]
    [result], patterns = summarize(rows, credits())
    assert (result["responses"], result["buyers"], result["segments"]["won"]) == (2, 1, 1)
    assert result["booked_minor"] == {"USD": 10025}
    assert not result["experiment"] and not patterns
    [result], patterns = summarize(
        [*rows, {**RESPONSE, "contact": "second", "deal": "x", "touch_id": "c"}]
    )
    assert patterns == result["recurring"] == [{"buyers": 2, "objection": "price"}]
    assert "price" in result["experiment"]
    assert "contact" not in result and "touch_id" not in result


def test_cohort_excludes_new_and_old_and_preserves_currency():
    [row], _ = summarize(
        [RESPONSE, {**RESPONSE, "occurred_at": START - DAY}, {**RESPONSE, "occurred_at": END}],
        credits([replace(WON, currency="EUR")]),
    )
    assert row["booked_minor"] == {"EUR": 10025}
    assert row["maturing"] == row["responses"] == 1
    assert row["gate"] == "multiple_currencies" and row["per_buyer_cents"] is None


def test_comparison_clock_begins_at_first_response():
    first = {
        **RESPONSE,
        "occurred_at": START,
        "deal": None,
        "touch_id": "z",
        "decision": "received",
    }
    late = replace(WON, closed_at=START + 7 * DAY, observed_at=START + 7 * DAY)
    [row], _ = summarize([RESPONSE, first], credits([late]))
    assert row["early_usd_cents"] == 0 and row["booked_minor"] == {"USD": 10025}
    early = replace(late, closed_at=late.closed_at - timedelta(milliseconds=1))
    [row], _ = summarize([first, RESPONSE], credits([early]))
    assert row["early_usd_cents"] == 10025 and row["early_won_buyers"] == 1


def test_overlapping_buyers_and_partial_tracking_are_excluded():
    rows, _ = summarize(
        [RESPONSE, {**RESPONSE, "reference": "v2"}],
        refs=[REF, {**REF, "reference": "v2", "issued_at": START + DAY}],
    )
    assert [r["gate"] for r in rows] == ["shared_buyers", "partial_tracking"]


def sample(name, buyers, won, amount=10000, policy=POLICY):
    responses, booked = [], {}
    for i in range(buyers):
        key = f"{name}_{i}"
        responses.append(
            {**RESPONSE, "reference": name, "contact": key, "deal": key, "touch_id": key}
        )
        if i < won:
            booked[key, key, key] = replace(WON, value_minor=amount)
    [row], _ = summarize(responses, booked, [{**REF, "reference": name}], policy=policy)
    return row


@pytest.mark.parametrize(
    ("buyers", "won", "expected"),
    [
        (29, 10, "insufficient_sample"),
        (80, 2, "insufficient_outcomes"),
        (80, 79, "insufficient_outcomes"),
        (30, 15, "too_uncertain"),
        (100, 30, "eligible"),
    ],
)
def test_sample_gates(buyers, won, expected):
    assert sample("a", buyers, won)["gate"] == expected


def test_workspace_evidence_threshold_can_be_stricter():
    assert (
        sample("v", 100, 30, policy=Policy(min_outcomes_for_proof=31))["gate"] == "policy_minimum"
    )


def test_only_suggest_retest_when_value_and_separated_rates_agree():
    a, b = sample("a", 100, 40), sample("b", 100, 10)
    assert ci.compare([b, a], measured=True) == {
        "status": "retest",
        "reference": "a",
        "control": "b",
        "eligible_versions": 2,
    }
    assert ci.compare([a, b], measured=False) == {"status": "incomplete_spend"}
    assert ci.compare([a], measured=True) == {"status": "insufficient_evidence"}
    assert ci.compare([a, sample("b", 100, 35)], measured=True)["status"] == "uncertain_rates"
    assert ci.compare([a, sample("b", 100, 10, 40000)], measured=True)["status"] == "tied_value"
    assert (
        ci.compare([a, sample("b", 100, 10, 50000)], measured=True)["status"] == "uncertain_rates"
    )
