"""Evidence, permission and cost invariants on signed Scalar events."""
import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from marketer import admetos_bus as bus
from marketer.revenue import opportunities as op
from marketer.revenue.sources import SourceRefused

NOW = datetime(2026, 7, 8, 13, tzinfo=UTC)
KEY = "local-fixture"
REFERENCE = "d74dcd72-207c-4b82-a905-f02aac74945e"
CONTACT = "urn:admetos:scalar:contact:4db152b1-6ec3-4cc9-ba4e-aef4f5259268"
RECEIPT = {
    "responseId": "833cfd4a-7c21-446b-9630-350abdea585a",
    "reference": REFERENCE, "contact": CONTACT, "occurredAt": "2026-06-12T08:00:00Z",
    "consent": {"purpose": "attribution", "granted": True, "policyVersion": "v1"},
}


def read(patch=None, envelope=None, *, key=KEY, review=True):
    data = dict(RECEIPT)
    if review:
        data.update(revision=1, decision="qualified", qualifiedAt="2026-06-13T00:00:00Z", objection="price")
    data.update(patch or {})
    event = {
        "specversion": "1.0", "type": bus.OPPORTUNITY_TYPES[int(review)],
        "source": "adm://scalar", "orgid": "org", "id": "event", "time": "2026-06-14T00:00:00Z",
        "subject": "urn:admetos:scalar:deal:example" if review else CONTACT, "data": data,
    }
    event.update(envelope or {})
    body = json.dumps(event).encode()
    signature = bus.sign_webhook(key, body, now=int(NOW.timestamp()))
    return op.parse_receipt(body, signature, [KEY], now=NOW)[1]


def test_receipt_and_review_share_only_opaque_identity():
    assert read(review=False).contact == read().contact == CONTACT
    assert read({"decision": "pending", "qualifiedAt": None}).qualifiedAt is None
    with pytest.raises(SourceRefused):
        read(key="wrong")


@pytest.mark.parametrize("patch", [
    {"revision": True}, {"revision": 0}, {"revision": 1.5}, {"qualifiedAt": None},
    {"decision": "disqualified"}, {"qualifiedAt": "2026-06-10T12:00:00Z"},
    {"qualifiedAt": "2026-06-14T00:00:01Z"}, {"occurredAt": "2026-06-12T08:00:00"},
    {"reference": "campaign"}, {"responseId": "bad"}, {"contact": "buyer@example.test"},
    {"contact": "urn:admetos:scalar:deal:one"}, {"objection": "raw text"}, {"body": "private text"},
])
def test_malformed_or_extra_data_never_credits_a_deal(patch):
    with pytest.raises(SourceRefused):
        read(patch)


@pytest.mark.parametrize("patch", [
    {"purpose": "marketing"}, {"granted": False}, {"granted": 1}, {"granted": "true"},
    {"policyVersion": ""}, {"purpose": "outreach"}, {"email": "buyer@example.test"},
])
def test_receipt_requires_explicit_attribution_permission(patch):
    with pytest.raises(SourceRefused):
        read({"consent": {**RECEIPT["consent"], **patch}}, review=False)


@pytest.mark.parametrize("patch", [
    {"subject": CONTACT}, {"time": "2027-01-01T00:00:00Z"}, {"orgid": ""},
    {"source": "adm://other"}, {"type": "unknown"}, {"specversion": "0.1"},
])
def test_reject_invalid_origin_or_time(patch):
    with pytest.raises(SourceRefused):
        read(envelope=patch)


def test_subject_must_match_contact():
    with pytest.raises(SourceRefused):
        read(envelope={"subject": CONTACT + "z"}, review=False)


def test_only_completed_days_with_a_full_followup_window():
    start, end = op.cohort_days(NOW)
    assert start == datetime(2026, 6, 1, tzinfo=UTC)
    assert end == datetime(2026, 7, 1, tzinfo=UTC)
    assert op.cohort_days(NOW - timedelta(hours=13)) == (start, end)


@pytest.mark.parametrize(("total", "days", "qualified", "tracked", "cents"), [
    ("300", 30, 2, True, 15000), ("300", 30, 1, True, 30000), ("300", 30, 0, True, None),
    ("300", 29, 2, True, None), ("300", 30, 2, False, None), ("-1", 30, 2, True, None),
    ("0", 30, 1, True, 0), ("1.01", 30, 2, True, 51),
])
def test_campaign_cost(total, days, qualified, tracked, cents):
    value, status = op.cost(Decimal(total), days, qualified, tracked)
    assert value == cents
    assert (status == "Measured") == (cents is not None)


def test_agent_cannot_issue_a_reference():
    from backend.auth import AuthCtx
    from backend.routes.revenue import VariantBody, issue_variant
    ctx = AuthCtx(user_id="u", email="example@example.test", agent_id="a")
    body = VariantBody(campaign_id=REFERENCE, creative_id=REFERENCE, fingerprint="a" * 64)
    with pytest.raises(HTTPException) as error:
        asyncio.run(issue_variant(body, ctx))
    assert error.value.status_code == 403
