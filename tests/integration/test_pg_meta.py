"""Real journal and transactions. The HTTP transport has no network access."""

import os
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from marketer import db
from marketer.config import settings
from marketer.repos import ads, ad_approvals
from marketer.services import ad_actions_exec as actions, ad_workflows, meta_ads, meta_receipts

pytestmark = pytest.mark.skipif(
    not os.getenv("MARKETER_DATABASE_URL"), reason="Requires PostgreSQL"
)


@pytest.fixture
async def pilot(monkeypatch):
    db._pool = None
    pool = await db.get_pool()
    user = str(uuid4())
    await pool.execute("insert into users (id,email) values ($1,$2)", user, user + "@example.test")
    account = await ads.create_account(
        user_id=user, platform="meta_ads", external_account_id="act_42", status="active"
    )
    account = await ads.set_account_governance(
        account.id, user_id=user, daily_cap_usd=Decimal(50), monthly_cap_usd=Decimal(250)
    )
    draft = await ads.create_campaign(
        user_id=user, ad_account_id=account.id, name="Test", daily_budget_usd=Decimal(10)
    )
    campaign = await ads.update_campaign(
        draft.id, user_id=user, status="active", external_campaign_id="99"
    )
    today = str(datetime.now(UTC).date())
    state = {"id": "99", "account_id": "42", "daily_budget": "1000", "status": "ACTIVE"}
    stats = dict(
        date_start=today,
        date_stop=today,
        account_id="42",
        account_currency="USD",
        campaign_id="99",
        spend="1.25",
        clicks="3",
        impressions="10",
    )
    calls = []

    def provider(req):
        assert (
            req.url.host == "graph.facebook.com"
            and req.headers["authorization"] == "Bearer illustrative"
        )
        if req.method == "POST":
            calls.append(parse_qs(req.content.decode()))
            raise httpx.ReadTimeout("lost response")
        path = req.url.path.split("/")[-1]
        data = {
            "act_42": dict(account_id="42", timezone_name="UTC", currency="USD"),
            "99": state,
            "insights": {"data": [stats]},
            "campaigns": {"data": [{"id": "99"}]},
        }[path]
        return httpx.Response(200, json=data)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(provider), **kw)
    )
    monkeypatch.setattr(settings, "ads_enabled", True)
    monkeypatch.setattr(
        settings, "meta_bindings", {meta_ads.binding(account): SecretStr("illustrative")}
    )
    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    monkeypatch.setattr(settings, "meta_growth_enabled", False)
    yield pool, account, campaign, state, stats, calls
    await pool.execute("delete from users where id=$1", user)
    await db.close_pool()


async def approve(campaign, amount):
    out = await actions.propose_budget_change(
        user_id=campaign.user_id, campaign_id=campaign.id, new_daily_budget_usd=Decimal(amount)
    )
    assert out["status"] == "pending_approval"
    return await ad_approvals.decide(
        UUID(out["approval_id"]), user_id=campaign.user_id, status="approved", decided_by="owner"
    )


async def test_timeout_reconcile_never_resends(pilot):
    pool, a, c, state, _, calls = pilot
    p = await approve(c, 8)
    for _ in range(2):
        with pytest.raises(actions.AdSpendDenied):
            await actions.execute_approved_budget_change(user_id=a.user_id, approval_id=p.id)
    assert calls == [{"daily_budget": ["800"]}]
    assert (await ads.get_campaign(c.id, user_id=a.user_id)).daily_budget_usd == 10
    assert (await ad_approvals.get(p.id, user_id=a.user_id)).status == "approved"
    state["daily_budget"] = "800"
    assert await meta_receipts.recover(a)
    assert not await meta_receipts.recover(a)
    assert (await ads.get_campaign(c.id, user_id=a.user_id)).daily_budget_usd == 8
    assert (await ad_approvals.get(p.id, user_id=a.user_id)).status == "executed"
    assert len(calls) == 1
    assert (
        await pool.fetchval(
            "select count(*) from ad_actions_log where user_id=$1 and action='budget.change'",
            a.user_id,
        )
        == 1
    )


async def test_delivery_corrections_and_preserved_outcomes(pilot):
    _, a, c, _, stats, calls = pilot
    today = datetime.now(UTC).date()
    await ads.upsert_metrics(
        user_id=a.user_id, ad_account_id=a.id, campaign_id=c.id, day=today, revenue_usd=Decimal(50)
    )
    for spend in ("1.25", "2.15", "2.15"):
        stats["spend"] = spend
        assert await ad_workflows.sync_account_metrics(user_id=a.user_id, account_id=a.id) == 1
    stats["campaign_id"] = "100"
    with pytest.raises(meta_ads.Held):
        await ad_workflows.sync_account_metrics(user_id=a.user_id, account_id=a.id)
    rows = await ads.campaign_metrics(c.id, user_id=a.user_id)
    assert len(rows) == 1 and rows[0].revenue_usd == 50 and rows[0].spend_usd == Decimal("2.15")
    assert (await ad_workflows.optimize_campaign(user_id=a.user_id, campaign_id=c.id))[
        "status"
    ] == "skipped"
    assert not calls


async def test_remote_state_account_and_caps(pilot, monkeypatch):
    _, a, c, state, stats, calls = pilot
    p = await approve(c, 14)

    async def run():
        with pytest.raises(actions.AdSpendDenied):
            await actions.execute_approved_budget_change(user_id=a.user_id, approval_id=p.id)

    await run()
    monkeypatch.setattr(settings, "meta_growth_enabled", True)
    stats["spend"] = "45"
    await run()
    stats["spend"] = "1"
    state["account_id"] = "73"
    await run()
    state["account_id"] = "42"
    state["daily_budget"] = "1300"
    await run()
    assert not calls
    state["daily_budget"] = "1000"
    await run()
    assert calls == [{"daily_budget": ["1400"]}]


@pytest.mark.parametrize("before,after", [("active", "paused"), ("paused", "active")])
async def test_linked_status(pilot, monkeypatch, before, after):
    _, a, c, state, _, calls = pilot
    c = await ads.update_campaign(c.id, user_id=a.user_id, status=before)
    state["status"] = before.upper()
    monkeypatch.setattr(settings, "meta_growth_enabled", True)
    with pytest.raises(actions.AdSpendDenied):
        await actions.execute_activation(user_id=a.user_id, campaign_id=c.id)
    p = await ad_approvals.create(
        user_id=a.user_id,
        ad_account_id=a.id,
        campaign_id=c.id,
        action="campaign.activate" if after == "active" else "campaign.paused",
        payload=meta_receipts.snapshot(c),
    )
    await ad_approvals.decide(p.id, user_id=a.user_id, status="approved", decided_by="owner")
    fn = (
        actions.execute_approved_activation if after == "active" else actions.execute_approved_pause
    )
    with pytest.raises(actions.AdSpendDenied):
        await fn(user_id=a.user_id, approval_id=p.id)
    assert calls == [{"status": [after.upper()]}]
    state["status"] = after.upper()
    assert await meta_receipts.recover(a)
    assert (await ads.get_campaign(c.id, user_id=a.user_id)).status == after


async def test_link_requires_unused_draft_and_verified_ownership(pilot):
    pool, a, c, state, _, calls = pilot
    await pool.execute("update ad_campaigns set external_campaign_id='' where id=$1", c.id)
    draft = await ads.create_campaign(user_id=a.user_id, ad_account_id=a.id, name="Pilot")
    state["account_id"] = "10"
    with pytest.raises(meta_ads.Held):
        await meta_ads.bind_campaign(a, draft.id, "99")
    state["account_id"] = "42"
    await meta_ads.bind_campaign(a, draft.id, "99")
    linked = await ads.get_campaign(draft.id, user_id=a.user_id)
    assert linked.external_campaign_id == "99" and linked.daily_budget_usd == 10
    with pytest.raises(meta_ads.Held):
        await meta_ads.bind_campaign(a, c.id, "99")
    assert not calls


async def test_background_recovery_is_read_only(pilot):
    pool, account, campaign, state, _, calls = pilot
    approval = await approve(campaign, 8)
    with pytest.raises(actions.AdSpendDenied):
        await actions.execute_approved_budget_change(
            user_id=account.user_id, approval_id=approval.id
        )
    await pool.execute(
        "update ad_meta_receipts set dispatched_at=now()-interval '2 minutes' where approval_id=$1",
        approval.id,
    )
    assert await meta_receipts.recover_pending() == {"held": 1, "confirmed": 0}
    state["daily_budget"] = "800"
    assert await meta_receipts.recover_pending() == {"held": 0, "confirmed": 1}
    assert await meta_receipts.recover_pending() == {"held": 0, "confirmed": 0}
    assert len(calls) == 1
