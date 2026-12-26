"""Real-Postgres tests for Revenue, through the route handlers.

The rules that matter are about refusal and money, so they run against an
actual database: a touch is refused without consent or for someone else's
campaign; outcomes are append-only and redeliveries are no-ops; a run is
reproducible and reconciles; a conversion stays blocked by default and is
approved at most once; the Scalar webhook maps an Admetos org to exactly one
account; and an Ads budget approval carries the campaign's revenue proof.

Route coroutines are called directly (not through TestClient) so everything
stays on the pool fixture's event loop. Skip without MARKETER_DATABASE_URL.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)

NOW = datetime.now(UTC)
PERSON = "urn:admetos:scalar:contact:c1"


@pytest.fixture
async def pool():
    from marketer import db

    db._pool = None
    p = await db.get_pool()
    yield p
    async with p.acquire() as conn:
        await conn.execute("delete from users")


def _ctx(uid: str):
    from backend.auth import AuthCtx
    return AuthCtx(user_id=uid, email=f"{uid}@t.com")


async def _setup(pool, *, org: str | None = None):
    from marketer.repos import ads

    uid = f"user_{uuid4().hex[:12]}"
    await pool.execute(
        "insert into users (id, email, admetos_org_id) values ($1, $2, $3)",
        uid, f"{uid}@t.com", org,
    )
    acc = await ads.create_account(
        user_id=uid, platform="google_ads", external_account_id="x", status="active")
    camp = await ads.create_campaign(
        user_id=uid, ad_account_id=acc.id, name="Spring search", status="active",
        daily_budget_usd=Decimal(10))
    return uid, camp, f"urn:admetos:marketer:ad_campaign:{camp.id}"


async def _consent(uid, purpose="attribution", state="granted", at=None, subject=PERSON):
    from backend.routes import revenue as r
    return await r.record_consent(r.ConsentBody(
        subject=subject, purpose=purpose, state=state, policy_version="privacy-2026-10",
        captured_at=at or NOW - timedelta(days=20)), ctx=_ctx(uid))


async def _touch(uid, urn, key="t1", at=None, **fields):
    from backend.routes import revenue as r
    return await r.record_touch(r.TouchBody(
        subject=PERSON, campaign_urn=urn, idempotency_key=key,
        occurred_at=at or NOW - timedelta(days=10), fields=fields), ctx=_ctx(uid))


async def _outcome(uid, ref, *, state="won", value=250_000, key=None):
    from backend.routes import revenue as r
    return await r.report_outcome(r.OutcomeBody(
        source_ref=ref, subject=PERSON, state=state, value_minor=value,
        closed_at=NOW - timedelta(days=2), idempotency_key=key or f"{ref}:{state}"), ctx=_ctx(uid))


async def test_touch_is_refused_without_consent_or_ownership(pool):
    from backend.routes import revenue as r

    uid, _camp, urn = await _setup(pool)
    _other, _c2, other_urn = await _setup(pool)

    with pytest.raises(HTTPException) as e:
        await _touch(uid, urn)
    assert e.value.status_code == 409  # no consent on record

    await _consent(uid)
    with pytest.raises(HTTPException) as e:
        await _touch(uid, other_urn)
    assert e.value.status_code == 404  # someone else's campaign

    with pytest.raises(HTTPException) as e:
        await r.record_touch(r.TouchBody(
            subject="ada@example.com", campaign_urn=urn, idempotency_key="x"), ctx=_ctx(uid))
    assert e.value.status_code == 422  # raw personal data is never a subject

    first = await _touch(uid, urn, utm_source="google", email="a@b.co")
    assert first["created"] and first["touch"]["fields"] == {"utm_source": "google"}
    again = await _touch(uid, urn, utm_source="google")
    assert again["created"] is False and again["touch"]["id"] == first["touch"]["id"]
    await _consent(uid, state="revoked", at=NOW - timedelta(hours=1))
    with pytest.raises(HTTPException) as denied:
        await _touch(uid, urn, key="late", at=NOW - timedelta(days=2))
    assert denied.value.status_code == 409


async def test_attribution_proof_and_reconciliation_end_to_end(pool):
    from backend.routes import revenue as r
    from marketer.repos import revenue as repo

    uid, _camp, urn = await _setup(pool)

    # Nothing recorded: empty, never a demo.
    empty = await r.overview(ctx=_ctx(uid))
    assert empty["latest_run"] is None and empty["campaigns"] == []
    assert empty["counts"] == {"touches": 0, "deals": 0, "subjects": 0, "awaiting": 0}

    await _consent(uid)
    await _touch(uid, urn)
    for i in range(3):
        await _outcome(uid, f"urn:admetos:scalar:deal:d{i}", state="open", value=0)
        await _outcome(uid, f"urn:admetos:scalar:deal:d{i}")
    dup = await _outcome(uid, "urn:admetos:scalar:deal:d0")
    assert dup["created"] is False

    run = await r.create_run(None, ctx=_ctx(uid))
    assert run["totals"]["won"] == 3 and run["totals"]["attributed"] == 3

    # API-reported deals do not prove anything under the default policy.
    proof = await r.campaign_proof(campaign_urn=urn, ctx=_ctx(uid))
    assert proof["status"] == "not_proven" and proof["excluded_unsigned"] == 3
    assert proof["causal_claim_allowed"] is False

    await r.set_policy(r.PolicyBody(require_signed_source=False), ctx=_ctx(uid))
    proof = await r.campaign_proof(campaign_urn=urn, ctx=_ctx(uid))
    assert proof["status"] == "proven" and proof["proven_revenue_minor"] == 750_000

    detail = await r.get_run(run["id"], ctx=_ctx(uid))
    assert detail["reconciliation"]["ok"] is True
    assert detail["campaign_names"][urn] == "Spring search"

    # A stored run that no longer matches its ledgers is caught.
    await pool.execute(
        """update revenue_runs set result = jsonb_set(result, '{rows,0,revenue_minor}', '1')
           where id = $1""", run["id"])
    detail = await r.get_run(run["id"], ctx=_ctx(uid))
    assert {i["code"] for i in detail["reconciliation"]["issues"]} == {"revenue_mismatch"}

    ov = await r.overview(ctx=_ctx(uid))
    assert ov["counts"]["deals"] == 3 and ov["campaigns"][0]["name"] == "Spring search"
    actions = [a.action for a in await repo.list_audit(uid)]
    assert "policy.changed" in actions and "run.created" in actions

    # Another account sees none of it.
    other, _c, _u = await _setup(pool)
    assert (await r.overview(ctx=_ctx(other)))["latest_run"] is None
    with pytest.raises(HTTPException):
        await r.get_run(run["id"], ctx=_ctx(other))


async def test_conversion_is_blocked_by_default_and_approved_once(pool):
    from backend.routes import revenue as r

    uid, _camp, urn = await _setup(pool)
    await _consent(uid)
    await _touch(uid, urn)
    won = await _outcome(uid, "urn:admetos:scalar:deal:d1")
    await r.create_run(None, ctx=_ctx(uid))
    oid = won["outcome"]["id"]

    blocked = await r.evaluate_conversion(
        r.ConversionBody(outcome_id=oid, destination="google_ads"), ctx=_ctx(uid))
    assert blocked.state == "blocked"
    assert "kill_switch_engaged" in blocked.blocked_reasons
    assert "conversion_consent_missing" in blocked.blocked_reasons

    await r.set_policy(r.PolicyBody(deliveries_enabled=True, require_signed_source=False), ctx=_ctx(uid))
    await _consent(uid, purpose="conversion_feedback")
    preview = await r.evaluate_conversion(
        r.ConversionBody(outcome_id=oid, destination="google_ads"), ctx=_ctx(uid))
    assert preview.state == "preview" and preview.id == blocked.id

    approved = await r.approve_conversion(preview.id, ctx=_ctx(uid))
    assert approved.state == "approved" and approved.approved_by == f"{uid}@t.com"
    with pytest.raises(HTTPException) as e:
        await r.approve_conversion(preview.id, ctx=_ctx(uid))
    assert e.value.status_code == 409

    # Revoking consent between preview and approval refuses the approval.
    meta = await r.evaluate_conversion(
        r.ConversionBody(outcome_id=oid, destination="meta_ads"), ctx=_ctx(uid))
    assert meta.state == "preview"
    await _consent(uid, purpose="conversion_feedback", state="revoked", at=NOW - timedelta(seconds=5))
    with pytest.raises(HTTPException) as e:
        await r.approve_conversion(meta.id, ctx=_ctx(uid))
    assert e.value.status_code == 409 and "conversion_consent_missing" in e.value.detail
    states = {c.destination: c.state for c in await r.list_conversions(limit=200, ctx=_ctx(uid))}
    assert states == {"google_ads": "approved", "meta_ads": "blocked"}


def _scalar_request(env: dict, secret: str) -> Request:
    body = json.dumps(env).encode()
    t = int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    req = Request({"type": "http", "method": "POST", "path": "/", "headers": []}, receive)
    return req, f"t={t},v1={sig}"


def _deal_event(org: str, event_id: str = "evt_1", **data) -> dict:
    """Scalar's deal.won envelope (tests/fixtures/scalar/deal_events.json)."""
    return {
        "specversion": "1.0", "id": event_id, "source": "adm://scalar",
        "type": "com.admetos.scalar.deal.won", "time": NOW.isoformat(),
        "subject": "urn:admetos:scalar:deal:d9", "orgid": org,
        "datacontenttype": "application/json",
        "actortype": "system", "actorid": "scalar",
        "data": {
            "object": {"is": "work", "title": "Ada in Enterprise", "state": "done"},
            "links": [{"urn": PERSON, "rel": "about", "is": "person", "title": "Ada"}],
            "amount": 900_000, "currency": "USD", **data,
        },
    }


class FakeBus:
    """The Admetos token endpoint and subscriptions API, in memory."""

    def __init__(self):
        self.subs: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.n = 0

    async def send(self, method, url, **kw):
        import httpx

        self.calls.append((method, url))
        assert kw["headers"]["traceparent"].startswith("00-")
        if url.endswith("/oauth2/token"):
            assert kw["data"]["resource"] == "urn:admetos:events"
            assert kw["data"]["scope"] == "events:subscribe"
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 300})
        assert kw["headers"]["authorization"] == "Bearer tok"
        if method == "GET":
            return httpx.Response(200, json={"subscriptions": list(self.subs.values())})
        if method == "POST":
            self.n += 1
            sid = f"sub_{self.n}"
            self.subs[sid] = {"id": sid, "filter": kw["json"]["filter"],
                              "endpoint": kw["json"]["endpoint"], "status": "active"}
            return httpx.Response(201, json={"id": sid, "secret": f"whsec_{sid}"})
        if method == "DELETE":
            return httpx.Response(204 if self.subs.pop(url.rsplit("/", 1)[1], None) else 404)
        raise AssertionError(url)


@pytest.mark.parametrize("alternate_first", (False, True))
async def test_scalar_mixed_publishers_keep_one_outcome_per_revision(pool, monkeypatch, alternate_first):
    """A change to the delivery key does not create a second booking."""
    import asyncio
    from pathlib import Path

    from backend.routes import revenue as r
    from marketer import admetos_bus
    from marketer.repos import revenue as repo

    org = f"org_{uuid4().hex[:8]}"
    uid, _, _ = await _setup(pool, org=org)
    cfg = admetos_bus.BusConfig(
        issuer="https://issuer.test", client_id="marketer-web", client_secret="s",
        events_url="https://events.test", secret_key=b"k" * 32,
    )
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: cfg)
    admetos_bus.reset_token_cache()
    bus = FakeBus()
    await admetos_bus.ensure_subscriptions(org, cfg=cfg, send=bus.send, origin="https://marketer.test")
    secrets = {row["filter"]: f"whsec_{sid}" for sid, row in bus.subs.items()}

    async def deliver(event):
        request, signature = _scalar_request(event, secrets[event["type"]])
        return await r.scalar_events(request, admetos_signature=signature)

    events = json.loads((Path(__file__).parents[1] / "fixtures/scalar/deal_events.json").read_text())
    won = events["won"] | {"orgid": org}
    # Same CloudEvent in the Orbit campaign branch fixture at 2119b2c.
    alternate = won | {"idempotencykey": "scalar_c0ddaa3a9eb009017dd06f02ba6cc86bab9ecbbf"}
    assert won["idempotencykey"] != alternate["idempotencykey"]
    first, second = (alternate, won) if alternate_first else (won, alternate)
    assert await deliver(first) == {"accepted": True, "duplicate": False}
    results = await asyncio.gather(*(deliver(ev) for ev in (second, first, second, first)))
    assert all(result == {"accepted": True, "duplicate": True} for result in results)
    [initial] = await repo.list_outcomes(uid)
    assert initial.value_minor == won["data"]["amount"]
    with pytest.raises(HTTPException) as conflict:
        await deliver(second | {"data": {**won["data"], "amount": 1}})
    assert conflict.value.status_code == 409
    for name in ("corrected", "reopened"):
        revision = events[name] | {"orgid": org}
        assert await deliver(revision) == {"accepted": True, "duplicate": False}
        assert await deliver(first) == {"accepted": True, "duplicate": True}
        [latest] = await repo.list_outcomes(uid)
        assert latest.event_id == revision["id"]
        assert latest.value_minor == revision["data"]["amount"]
    assert latest.state == "open" and not await repo.outcome_is_current(uid, initial)
    assert await pool.fetchval("select count(*) from revenue_outcomes where user_id=$1", uid) == 3
    assert sum(a.action == "outcome.reported" for a in await repo.list_audit(uid)) == 3


async def test_scalar_webhook_subscribes_maps_org_and_dedupes(pool, monkeypatch):
    import base64

    from backend.routes import revenue as r
    from marketer import admetos_bus
    from marketer.repos import revenue as repo

    org = f"org_{uuid4().hex[:8]}"
    uid, _camp, _urn = await _setup(pool, org=org)

    monkeypatch.setattr(admetos_bus, "bus_config", lambda: None)
    req, sig = _scalar_request(_deal_event(org), "whsec_test")
    with pytest.raises(HTTPException) as e:
        await r.scalar_events(req, admetos_signature=sig)
    assert e.value.status_code == 503  # not configured: refused, never trusted

    cfg = admetos_bus.BusConfig(
        issuer="https://issuer.test", client_id="marketer-web", client_secret="s",
        events_url="https://events.test", secret_key=base64.b64decode(base64.b64encode(b"k" * 32)))
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: cfg)
    admetos_bus.reset_token_cache()
    bus = FakeBus()
    origin = "https://marketer.test"
    endpoint = f"{origin}/api/v1/revenue/sources/scalar/events"
    first = await admetos_bus.ensure_subscriptions(org, cfg=cfg, send=bus.send, origin=origin)
    # Six Scalar events, the Accounts member and person wildcards, and one
    # per org and agent lifecycle type.
    count = len(admetos_bus.SUBSCRIPTIONS)
    assert count == 8 + len(admetos_bus.LIFECYCLE_TYPES)
    assert first.ok and len(first.created) == count and not first.kept
    assert {s["endpoint"] for s in bus.subs.values()} == {endpoint, f"{origin}/api/v1/admetos/events"}
    again = await admetos_bus.ensure_subscriptions(org, cfg=cfg, send=bus.send, origin=origin)
    assert again.ok and sorted(again.kept) == sorted(first.created) and not again.created
    # A subscription the bus lists but whose secret Marketer never held is removed.
    bus.subs["sub_x"] = {"id": "sub_x", "filter": admetos_bus.CONSUMED_EVENT_TYPES[0],
                         "endpoint": endpoint, "status": "active"}
    third = await admetos_bus.ensure_subscriptions(org, cfg=cfg, send=bus.send, origin=origin)
    assert third.ok and third.removed == ["sub_x"] and len(third.kept) == count
    # Secrets are sealed at rest and bound to their row.
    rows = await pool.fetch("select subscription_id, sealed_secret from admetos_subscriptions where org_id = $1", org)
    assert len(rows) == count and all(x["sealed_secret"].startswith("v1:") for x in rows)
    assert all("whsec_" not in x["sealed_secret"] for x in rows)
    assert admetos_bus.open_secret(cfg.secret_key, rows[0]["sealed_secret"],
                                   admetos_bus.secret_aad("org_other", rows[0]["subscription_id"])) is None

    secret = f"whsec_{first.created[0]}"
    # The member subscription's secret does not verify a deal.
    req, sig = _scalar_request(_deal_event(org, "evt_m"), f"whsec_{first.created[6]}")
    with pytest.raises(HTTPException) as e:
        await r.scalar_events(req, admetos_signature=sig)
    assert e.value.status_code == 401
    req, sig = _scalar_request(_deal_event(org), secret)
    assert await r.scalar_events(req, admetos_signature=sig) == {"accepted": True, "duplicate": False}
    req, sig = _scalar_request(_deal_event(org), secret)
    assert await r.scalar_events(req, admetos_signature=sig) == {"accepted": True, "duplicate": True}
    [row] = await repo.list_outcomes(uid)
    assert (row.source, row.evidence_level, row.value_minor, row.title) == (
        "scalar", "signed_source", 900_000, "Ada in Enterprise")
    # The audit names the source, and a conversion decision lists the deal by title.
    assert any(a.actor == "scalar" and a.action == "outcome.reported" for a in await repo.list_audit(uid))
    await r.evaluate_conversion(r.ConversionBody(outcome_id=row.id, destination="google_ads"), ctx=_ctx(uid))
    [conv] = await r.list_conversions(limit=10, ctx=_ctx(uid))
    assert conv.outcome_title == "Ada in Enterprise"

    # A secret of another org's subscription does not verify this org's event.
    req, sig = _scalar_request(_deal_event(org, "evt_x"), "whsec_test")
    with pytest.raises(HTTPException) as e:
        await r.scalar_events(req, admetos_signature=sig)
    assert e.value.status_code == 401

    # No amount: on the ledger, marked, never credited.
    env = _deal_event(org, "evt_3", amount=None, currency=None)
    env["subject"] = "urn:admetos:scalar:deal:d10"
    req, sig = _scalar_request(env, secret)
    assert (await r.scalar_events(req, admetos_signature=sig))["accepted"] is True
    rows = {o.source_ref: o for o in await repo.list_outcomes(uid)}
    blank = rows["urn:admetos:scalar:deal:d10"]
    assert blank.value_minor is None and blank.not_creditable_reason == "no_amount"
    run = await r.create_run(None, ctx=_ctx(uid))
    ev = {e["source_ref"]: e for e in run["result"]["outcomes"]}
    assert ev["urn:admetos:scalar:deal:d10"]["reason"] == "not_creditable"

    # A verified event for an org no single account maps to is acknowledged
    # and ignored, so the bus does not retry it into a dead letter.
    other = f"org_{uuid4().hex[:8]}"
    await admetos_bus.ensure_subscriptions(other, cfg=cfg, send=bus.send, origin=origin)
    osid = (await pool.fetchval(
        "select subscription_id from admetos_subscriptions where org_id = $1 and filter = 'com.admetos.scalar.deal.won' limit 1",
        other))
    req, sig = _scalar_request(_deal_event(other, "evt_2"), f"whsec_{osid}")
    assert (await r.scalar_events(req, admetos_signature=sig))["accepted"] is False


async def test_budget_approval_carries_revenue_proof(pool):
    from backend.routes import revenue as r
    from marketer.repos import ad_approvals
    from marketer.services import ad_actions_exec as ex

    uid, camp, urn = await _setup(pool)
    await _consent(uid)
    await _touch(uid, urn)
    await _outcome(uid, "urn:admetos:scalar:deal:d1")
    await r.create_run(None, ctx=_ctx(uid))

    async def apply_fn(campaign, budget):
        return {"applied": "stub"}

    out = await ex.propose_budget_change(
        user_id=uid, campaign_id=camp.id, new_daily_budget_usd=Decimal(100), apply_fn=apply_fn)
    assert out["status"] == "pending_approval"
    approval = await ad_approvals.get(out["approval_id"], user_id=uid)
    proof = approval.payload["revenue_proof"]
    assert proof["campaign_urn"] == urn
    assert proof["status"] == "not_proven"  # one API-reported deal proves nothing
    assert proof["excluded_unsigned"] == 1 and proof["proven_revenue_minor"] == 0
    assert approval.payload["new_daily_budget_usd"] == "100"


async def test_scalar_review_before_receipt_and_withdrawal(pool):
    """A late form and duplicate delivery must preserve just one eligible response."""
    from marketer import admetos_bus as bus
    from marketer.revenue import opportunities as op
    from marketer.revenue.sources import SourceRefused

    user, campaign, _ = await _setup(pool, org="org_receipt")
    creative = await pool.fetchval(
        "insert into ad_creatives(user_id,campaign_id) values($1,$2) returning id",
        user, campaign.id,
    )
    [version] = await op.variants(user)
    issued = await op.issue(user, campaign.id, creative, version["fingerprint"])
    start, _ = op.cohort_days(NOW)
    await pool.execute("update revenue_variant_refs set issued_at=$1 where reference=$2",
                       start, issued["reference"])
    occurred = start + timedelta(days=1)
    payload = dict(reference=str(issued["reference"]), contact=PERSON, responseId=str(uuid4()),
                   occurredAt=occurred.isoformat(),
                   consent=dict(purpose="attribution", granted=True, policyVersion="v1"))

    async def deliver(review, **patch):
        data = dict(payload)
        if review:
            data.update(revision=1, decision="qualified", objection="trust",
                        qualifiedAt=(occurred + timedelta(hours=1)).isoformat())
        data.update(patch)
        event = dict(specversion="1.0", id="event_review" if review else "event_form",
                     type=bus.OPPORTUNITY_TYPES[int(review)], orgid="org_receipt",
                     source="adm://scalar", time=(occurred + timedelta(days=1)).isoformat(),
                     subject="urn:admetos:scalar:deal:d1" if review else PERSON, data=data)
        raw = json.dumps(event).encode()
        signed = bus.sign_webhook("fixture", raw, now=int(NOW.timestamp()))
        return await op.ingest(user, *op.parse_receipt(raw, signed, ["fixture"], now=NOW))

    assert (await deliver(True))["accepted"]
    assert (await deliver(True))["duplicate"]
    assert (await deliver(False))["accepted"]
    with pytest.raises(SourceRefused, match="conflicting"):
        await deliver(True, objection="timing")
    assert await pool.fetchval("select count(*) from revenue_touches where user_id=$1", user) == 1
    assert (await op.report(user, campaign.id, NOW))["qualified"] == 1
    await _consent(user, state="revoked", at=NOW - timedelta(days=1))
    assert (await op.report(user, campaign.id, NOW))["qualified"] == 0


@pytest.mark.skipif(os.getenv("SCALAR_ISOLATED_BUS") != "1", reason="run from the Scalar lab")
async def test_admetos_bus_from_scalar(monkeypatch):
    """Read six original signed deliveries on stdin, only on the lab's private socket."""
    import sys
    from uuid import UUID

    from backend.routes import revenue as r
    from marketer import admetos_bus, db
    from marketer.repos import revenue as repo
    from marketer.revenue import opportunities as op

    pool = await db.get_pool()
    assert await pool.fetchval(
        "select current_database()='marketer_lab' and current_user='scalar' and inet_server_addr() is null"
    )
    deliveries = json.load(sys.stdin)
    events = {json.loads(d["body"])["type"]: d for d in deliveries}
    assert set(events) == set(admetos_bus.CONSUMED_EVENT_TYPES + admetos_bus.OPPORTUNITY_TYPES)
    assert len(deliveries) == 6
    receipt = json.loads(events[admetos_bus.OPPORTUNITY_TYPES[0]]["body"])
    org = receipt["orgid"]
    uid, campaign, _ = await _setup(pool, org=org)
    creative = await pool.fetchval(
        "insert into ad_creatives(user_id,campaign_id) values($1,$2) returning id", uid, campaign.id
    )
    [version] = await op.variants(uid)
    issued = await op.issue(uid, campaign.id, creative, version["fingerprint"])
    occurred = op.instant(receipt["data"]["occurredAt"])
    await pool.execute(
        "update revenue_variant_refs set reference=$1,issued_at=$2 where reference=$3",
        UUID(receipt["data"]["reference"]), occurred - timedelta(minutes=1), issued["reference"],
    )
    cfg = admetos_bus.BusConfig(
        issuer="https://issuer.test", client_id="lab", client_secret="lab",
        events_url="https://events.test", secret_key=os.urandom(32),
    )
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: cfg)
    for i, (kind, delivery) in enumerate(events.items()):
        sid = f"sub_{i}"
        await pool.execute(
            """insert into admetos_subscriptions(org_id, subscription_id, filter, endpoint, sealed_secret)
               values ($1,$2,$3,$4,$5)""", org, sid, kind, "https://marketer.example.com/events",
            admetos_bus.seal_secret(cfg.secret_key, delivery["key"], admetos_bus.secret_aad(org, sid)),
        )

    async def deliver(d):
        async def receive():
            return {"type": "http.request", "body": d["body"].encode(), "more_body": False}
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": []}, receive)
        return await r.scalar_events(request, admetos_signature=d["signature"])

    # Reverse causal order, then replay. The latest deal must still be lost.
    order = ["opportunity.reviewed", "deal.lost", "deal.reopened", "deal.corrected", "deal.won", "response.attributed"]
    for duplicate in [False, True]:
        for suffix in order:
            result = await deliver(events[f"com.admetos.scalar.{suffix}"])
            assert result == {"accepted": True, "duplicate": duplicate}, suffix
    history = await pool.fetch(
        "select state,value_minor,closed_at from revenue_outcomes where user_id=$1 order by observed_at", uid,
    )
    assert [row["state"] for row in history] == ["won", "won", "open", "lost"]
    assert [row["value_minor"] for row in history[:3]] == [250000, 240000, None]
    assert history[0]["closed_at"] == history[1]["closed_at"]
    [current] = await repo.list_outcomes(uid)
    assert current.state == "lost" and await repo.outcome_is_current(uid, current)
    assert await pool.fetchval("select count(*) from revenue_responses where user_id=$1", uid) == 1
    assert await pool.fetchval("select count(*) from revenue_touches where user_id=$1", uid) == 1
    assert await pool.fetchval("select count(*) from revenue_opportunity_events where user_id=$1", uid) == 2
    assert not await pool.fetchval("select count(*) from revenue_consents where user_id=$1 and purpose <> 'attribution'", uid)
    await db.close_pool()
