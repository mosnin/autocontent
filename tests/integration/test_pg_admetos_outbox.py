"""Marketer's Admetos outbox against real Postgres: events are queued in the
transaction that makes the change (and vanish with it on rollback), once per
change, only for accounts mapped to an org; the drain claims each row once,
retries outages on the contract's schedule, turns refusals into dead letters,
and a redrive sends the same envelope again.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import jsonschema
import pytest

from marketer import admetos_bus, admetos_outbox as ob

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "admetos.event.schema.json").read_text())
ORG = "oborg_1"


def _cfg() -> admetos_bus.BusConfig:
    return admetos_bus.BusConfig(issuer="https://accounts.test", client_id="marketer-web",
                                 client_secret="s", events_url="https://events.test", secret_key=b"")


@pytest.fixture
async def pool(monkeypatch):
    from marketer import db

    monkeypatch.setattr(ob, "publish_config", _cfg)
    admetos_bus.reset_token_cache()
    db._pool = None
    p = await db.get_pool()
    await p.execute("delete from admetos_outbox")
    yield p
    async with p.acquire() as conn:
        await conn.execute("delete from admetos_outbox")
        await conn.execute("delete from users where email like '%@outbox-it.test'")


async def _user(pool, org: str | None = ORG) -> str:
    uid = f"user_{uuid4().hex[:12]}"
    await pool.execute("insert into users (id, email, admetos_org_id) values ($1, $2, $3)",
                       uid, f"{uid}@outbox-it.test", org)
    return uid


async def _niche(pool, uid):
    return await pool.fetchval(
        """insert into niches (user_id, title, description, target_audience,
               visual_style, voice, target_duration_sec, scene_count,
               posting_windows, platforms, daily_spend_cap_usd)
           values ($1,'t','d','a','v','onyx',30,2,'[]'::jsonb,'{tiktok}',5.0)
           returning id""", uid)


async def _rows(pool):
    rows = await pool.fetch("select * from admetos_outbox order by created_at, id")
    return [dict(r) | {"envelope": json.loads(r["envelope"])} for r in rows]


async def test_campaign_events_are_queued_with_the_change(pool):
    from marketer.repos import campaigns

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Spring launch", budget_usd=Decimal("10"))
    await campaigns.set_status(c.id, user_id=uid, status="running")
    await campaigns.set_status(c.id, user_id=uid, status="running")  # no move, no event
    await campaigns.set_status(c.id, user_id=uid, status="paused")
    rows = await _rows(pool)
    assert [r["type"] for r in rows] == [
        "com.admetos.marketer.campaign.created",
        "com.admetos.marketer.campaign.updated",
        "com.admetos.marketer.campaign.updated",
    ]
    for r in rows:
        jsonschema.validate(r["envelope"], SCHEMA)
        assert r["org_id"] == ORG and r["envelope"]["orgid"] == ORG
        assert r["subject"] == f"urn:admetos:marketer:campaign:{c.id}"
    assert [r["envelope"]["data"]["object"]["state"] for r in rows] == ["open", "active", "open"]
    assert rows[0]["envelope"]["data"]["object"]["title"] == "Spring launch"


async def test_unmapped_accounts_publish_nothing(pool):
    from marketer.repos import campaigns

    uid = await _user(pool, org=None)
    await campaigns.create(user_id=uid, name="Private", budget_usd=Decimal("10"))
    assert await _rows(pool) == []


async def test_a_rolled_back_change_queues_nothing(pool):
    uid = await _user(pool)
    with pytest.raises(RuntimeError):
        async with pool.acquire() as conn, conn.transaction():
            cid = await conn.fetchval(
                "insert into campaigns (user_id, name, budget_usd) values ($1, 'x', 1) returning id",
                uid)
            assert await ob.queue_campaign(conn, cid, "campaign.created")
            raise RuntimeError("the change fails")
    assert await _rows(pool) == []


async def test_published_articles_and_posted_videos_are_assets(pool):
    from marketer.models import JobStatus
    from marketer.repos import article_revisions, campaigns, jobs as jobs_repo

    uid = await _user(pool)
    niche = await _niche(pool, uid)
    camp = await campaigns.create(user_id=uid, name="Spring launch", budget_usd=Decimal("10"))
    await pool.execute("delete from admetos_outbox")
    aid = await pool.fetchval(
        """insert into articles (user_id, niche_id, topic, title, campaign_id,
               publication_state, scheduled_at)
           values ($1, $2, 'seo', 'How to rank', $3, 'scheduled', now() - interval '1 minute')
           returning id""", uid, niche, camp.id)
    assert await article_revisions.publish_due() == 1
    assert await article_revisions.publish_due() == 0

    job = await jobs_repo.create(user_id=uid, niche_id=niche, platform="tiktok", campaign_id=camp.id)
    job.provider_post_id = "ayr_1"
    job.status = JobStatus.done
    await jobs_repo.save_snapshot(job, posted=True)
    await jobs_repo.save_snapshot(job, posted=True)  # Ayrshare repeats itself: one event

    rows = await _rows(pool)
    assert [r["subject"] for r in rows] == [
        f"urn:admetos:marketer:article:{aid}", f"urn:admetos:marketer:video:{job.id}"]
    assert {r["type"] for r in rows} == {"com.admetos.marketer.asset.published"}
    art, vid = (r["envelope"]["data"] for r in rows)
    assert art["object"] == {"is": "document", "title": "How to rank"}
    assert vid["object"] == {"is": "file", "title": "Video for tiktok", "mediaType": "video/mp4"}
    link = {"rel": "part_of", "urn": f"urn:admetos:marketer:campaign:{camp.id}", "is": "work",
            "title": "Spring launch"}
    assert art["links"] == [link] and vid["links"] == [link]
    for r in rows:
        jsonschema.validate(r["envelope"], SCHEMA)


class Bus:
    """The token endpoint and POST /v1/events, answering from a script."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.sent: list[dict] = []

    async def send(self, method, url, **kw):
        if url.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 300})
        await asyncio.sleep(0)
        self.sent.append(json.loads(kw["content"])["events"][0])
        a = self.answers.pop(0) if self.answers else httpx.Response(202)
        if isinstance(a, Exception):
            raise a
        return a


async def _one_event(pool) -> str:
    from marketer.repos import campaigns

    uid = await _user(pool)
    await campaigns.create(user_id=uid, name="One", budget_usd=Decimal("1"))
    (row,) = await _rows(pool)
    return row["id"]


async def test_drain_retries_an_outage_then_publishes(pool):
    eid = await _one_event(pool)
    bus = Bus(httpx.Response(503))
    now = datetime.now(UTC)
    assert await ob.drain(cfg=_cfg(), send=bus.send, now=now) == {"published": 0, "retried": 1, "dropped": 0}
    (row,) = await _rows(pool)
    assert row["attempts"] == 1 and row["claim_id"] is None and row["last_error"] == "bus HTTP 503"
    assert abs((row["next_attempt_at"] - now).total_seconds() - 30) < 1
    # Not due yet: nothing is sent.
    assert await ob.drain(cfg=_cfg(), send=bus.send, now=now + timedelta(seconds=10)) == {
        "published": 0, "retried": 0, "dropped": 0}
    later = now + timedelta(seconds=31)
    assert (await ob.drain(cfg=_cfg(), send=bus.send, now=later))["published"] == 1
    (row,) = await _rows(pool)
    assert row["published_at"] is not None and row["attempts"] == 2
    assert [e["id"] for e in bus.sent] == [eid, eid]
    assert bus.sent[0] == bus.sent[1]  # every attempt sends the same envelope


async def test_a_refusal_is_a_dead_letter_an_operator_can_redrive(pool):
    eid = await _one_event(pool)
    bus = Bus(httpx.Response(422, json={"code": "hop_limit"}))
    assert (await ob.drain(cfg=_cfg(), send=bus.send))["dropped"] == 1
    (dead,) = await ob.dead_letters()
    assert dead["eventId"] == eid and dead["error"] == "bus HTTP 422 hop_limit"
    assert dead["attempts"] == 1 and dead["type"] == "com.admetos.marketer.campaign.created"
    assert "data" not in dead and "envelope" not in dead
    assert await ob.redrive(eid) and not await ob.redrive(eid)
    assert (await ob.drain(cfg=_cfg(), send=bus.send))["published"] == 1
    assert await ob.dead_letters() == []
    (row,) = await _rows(pool)
    assert row["redriven_at"] is not None


async def test_the_last_failed_attempt_is_a_dead_letter(pool):
    await _one_event(pool)
    await pool.execute("update admetos_outbox set attempts = 7")
    bus = Bus(httpx.Response(500))
    assert (await ob.drain(cfg=_cfg(), send=bus.send))["dropped"] == 1
    (dead,) = await ob.dead_letters()
    assert dead["attempts"] == 8


async def test_two_drains_send_each_row_once(pool):
    from marketer.repos import campaigns

    uid = await _user(pool)
    for i in range(5):
        await campaigns.create(user_id=uid, name=f"c{i}", budget_usd=Decimal("1"))
    bus = Bus()
    a, b = await asyncio.gather(ob.drain(cfg=_cfg(), send=bus.send), ob.drain(cfg=_cfg(), send=bus.send))
    assert a["published"] + b["published"] == 5
    assert len(bus.sent) == 5 and len({e["id"] for e in bus.sent}) == 5


async def test_old_rows_are_pruned(pool):
    await _one_event(pool)
    await ob.drain(cfg=_cfg(), send=Bus().send)
    await pool.execute("update admetos_outbox set published_at = now() - interval '8 days'")
    await ob.drain(cfg=_cfg(), send=Bus().send)
    assert await _rows(pool) == []


async def test_repeated_draft_delivery_is_one_campaign_and_one_outbox_event(pool):
    from marketer import actor
    from marketer.repos import campaigns

    uid, other, request_id = await _user(pool), await _user(pool, "other"), uuid4()
    fields = dict(user_id=uid, name="Review", budget_usd=Decimal("10"), request_id=request_id,
                  goal={"metric": "clicks", "value": 4}, objective="Approved objective")
    actor.bind("agt_fixture")
    try:
        drafts = await asyncio.gather(*(campaigns.create(**fields) for _ in range(16)))
        assert len({draft.id for draft in drafts}) == 1
        assert all(draft.status == "draft" for draft in drafts)
        assert len(await _rows(pool)) == 1
        assert len(await campaigns.list_for_user(uid, request_id=request_id)) == 1
        assert await campaigns.list_for_user(other, request_id=request_id) == []
        again = await campaigns.create(**(fields | {"budget_usd": Decimal("10.00")}))
        assert again.id == drafts[0].id
        for delta in ({"name": "New"}, {"budget_usd": Decimal("11")}, {"goal": None}):
            with pytest.raises(campaigns.CampaignRequestConflict):
                await campaigns.create(**(fields | delta))
        actor.bind("agt_different")
        with pytest.raises(campaigns.CampaignRequestConflict):
            await campaigns.create(**fields)
        assert len(await _rows(pool)) == 1
        second = await campaigns.create(**(fields | {"user_id": other}))
        assert second.id != drafts[0].id
        await pool.execute("delete from campaigns where id=$1 and user_id=$2", second.id, other)
        with pytest.raises(campaigns.CampaignRequestConflict):
            await campaigns.create(**(fields | {"user_id": other}))
        assert await campaigns.list_for_user(other, request_id=request_id) == []
    finally:
        actor.bind(None)


async def test_draft_reservation_rolls_back_with_outbox_failure(pool, monkeypatch):
    from marketer.repos import campaigns

    async def unavailable(*args):
        raise RuntimeError("simulated rollback")

    uid, key = await _user(pool), uuid4()
    fields = dict(user_id=uid, name="Plan", budget_usd=Decimal("1.00"), request_id=key)
    with monkeypatch.context() as mp:
        mp.setattr(ob, "queue_campaign", unavailable)
        with pytest.raises(RuntimeError, match="rollback"):
            await campaigns.create(**fields)
    assert await campaigns.list_for_user(uid) == []
    assert not await pool.fetchval("select 1 from campaign_requests where request_id=$1", key)
    draft = await campaigns.create(**fields)
    assert (await campaigns.list_for_user(uid, request_id=key))[0].id == draft.id
    assert len(await _rows(pool)) == 1


async def test_revision_pins_budget_plan_and_lanes_until_commit(pool):
    import asyncio

    from marketer.repos import campaigns

    uid = await _user(pool)
    row = await campaigns.create(
        user_id=uid, name="Synthetic review", request_id=uuid4(), budget_usd=Decimal("13.00")
    )
    niche = await _niche(pool, uid)

    async def revision():
        campaign = await campaigns.get(row.id, user_id=uid)
        items = await campaigns.list_items(row.id, user_id=uid)
        assert campaigns.launch_revision(campaign, items) == campaigns.launch_revision(
            campaign, list(reversed(items))
        )
        return campaigns.launch_revision(campaign, items)

    async def start(expected):
        return await campaigns.set_status(
            row.id, user_id=uid, status="running", expected_revision=expected
        )

    old = [await revision()]
    lane = await campaigns.add_item(
        campaign_id=row.id, user_id=uid, kind="video", ref_id=niche
    )
    old.append(await revision())
    await campaigns.add_item(
        campaign_id=row.id, user_id=uid, kind="video", ref_id=niche, cadence_per_week=6
    )
    old.append(await revision())
    await campaigns.set_item_enabled(lane.id, user_id=uid, enabled=False)
    old.append(await revision())
    await campaigns.add_item(
        campaign_id=row.id, user_id=uid, kind="article", ref_id=niche
    )
    old.append(await revision())
    await campaigns.update_plan(row.id, user_id=uid, channels=["article"])
    old.append(await revision())
    await pool.execute("update campaigns set budget_usd=15 where id=$1", row.id)
    expected = await revision()
    assert len(set([*old, expected])) == len(old) + 1
    for stale in old:
        with pytest.raises(campaigns.StaleCampaign):
            await start(stale)
    assert (await campaigns.get(row.id, user_id=uid)).status == "draft"
    assert len(await _rows(pool)) == 1
    assert await campaigns.set_status(
        row.id, user_id=await _user(pool), status="running", expected_revision=expected
    ) is None
    outcomes = await asyncio.gather(*(start(expected) for _ in range(16)), return_exceptions=True)
    assert sum(isinstance(o, campaigns.StaleCampaign) for o in outcomes) == 15
    assert sum(getattr(o, "status", None) == "running" for o in outcomes) == 1
    assert [r["type"] for r in await _rows(pool)] == [
        "com.admetos.marketer.campaign.created",
        "com.admetos.marketer.campaign.updated",
    ]
    await campaigns.set_status(row.id, user_id=uid, status="completed")
    with pytest.raises(campaigns.StaleCampaign):
        await campaigns.set_status(row.id, user_id=uid, status="running")
    assert (await campaigns.get(row.id, user_id=uid)).status == "completed"
