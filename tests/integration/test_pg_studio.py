"""The campaign object and the Studio against real Postgres: the plan is
stored and read back, every read and write is scoped to the account that
owns the record, a generation records its prompt, model, provider and cost
in integer minor units (and its spend rolls up to the campaign), a budget
that is spent refuses more, a failure keeps its spend, linking a posted
video publishes asset.published with no prompt or copy in it, and variants
are graded from post_metrics.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import jsonschema
import pytest

from marketer import admetos_bus, admetos_outbox as ob

from ..studio_fake import FakeAdapter

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "admetos.event.schema.json").read_text())
ORG = "studio_org_1"
SECRET_PROMPT = "launch copy for the unannounced Falcon X pricing"


def _cfg() -> admetos_bus.BusConfig:
    return admetos_bus.BusConfig(issuer="https://accounts.test", client_id="marketer-web",
                                 client_secret="s", events_url="https://events.test", secret_key=b"")


@pytest.fixture
async def pool(monkeypatch):
    from marketer import db

    monkeypatch.setattr(ob, "publish_config", _cfg)
    db._pool = None
    p = await db.get_pool()
    yield p
    async with p.acquire() as conn:
        await conn.execute("delete from admetos_outbox where org_id = $1", ORG)
        await conn.execute("delete from users where email like '%@studio-it.test'")


async def _user(pool, org: str | None = ORG) -> str:
    uid = f"user_{uuid4().hex[:12]}"
    await pool.execute("insert into users (id, email, admetos_org_id) values ($1, $2, $3)",
                       uid, f"{uid}@studio-it.test", org)
    return uid


async def _niche(pool, uid):
    return await pool.fetchval(
        """insert into niches (user_id, title, description, target_audience,
               visual_style, voice, target_duration_sec, scene_count,
               posting_windows, platforms, daily_spend_cap_usd)
           values ($1,'t','d','a','v','onyx',30,2,'[]'::jsonb,'{tiktok}',5.0)
           returning id""", uid)


async def _posted_job(pool, uid, niche, post_id="ayr_studio"):
    return await pool.fetchval(
        """insert into jobs (user_id, niche_id, platform, status, payload)
           values ($1, $2, 'tiktok', 'done', jsonb_build_object('provider_post_id', $3::text))
           returning id""", uid, niche, post_id)


async def _spend(uid, asset_id):
    from marketer.services.spend_context import SpendContext, _default_record

    return SpendContext(user_id=uid, niche_id=None, job_id=None, studio_asset_id=asset_id,
                        record=_default_record)


async def test_the_campaign_plan_is_stored_and_scoped(pool):
    from marketer.repos import campaigns

    owner, other = await _user(pool), await _user(pool)
    c = await campaigns.create(
        user_id=owner, name="Spring launch", budget_usd=Decimal("250.00"),
        goal={"metric": "signups", "target": 500}, channels=["tiktok", "blog"],
        audience={"search": {"q": "founders", "is": "person", "limit": 20}})
    got = await campaigns.get(c.id, user_id=owner)
    assert got.goal == {"metric": "signups", "target": 500}
    assert got.audience == {"search": {"q": "founders", "is": "person", "limit": 20}}
    assert got.channels == ["tiktok", "blog"]
    assert await campaigns.get(c.id, user_id=other) is None
    assert await campaigns.update_plan(c.id, user_id=other, channels=["x_ads"]) is None
    up = await campaigns.update_plan(c.id, user_id=owner, goal=None, channels=["email"])
    assert up.goal is None and up.channels == ["email"] and up.audience == got.audience
    # A campaign made without a plan reads exactly as before.
    plain = await campaigns.create(user_id=owner, name="Old", budget_usd=Decimal("5"))
    assert (plain.goal, plain.audience, plain.channels) == (None, None, [])


async def test_a_generation_records_prompt_model_provider_and_cost(pool, tmp_path):
    from marketer.repos import campaigns, studio_assets
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Launch", budget_usd=Decimal("10.00"))
    fake = FakeAdapter("copy", cost="0.0420")
    row = await service.submit(user_id=uid, kind="copy", prompt=SECRET_PROMPT, campaign_id=c.id,
                               adapters=(fake,))
    assert row["status"] == "generating" and fake.calls == []
    done = await service.run(user_id=uid, asset_id=row["id"], adapters=(fake,),
                             spend_factory=_spend, out_dir=tmp_path)
    assert done["status"] == "ready"
    assert (done["prompt"], done["model"], done["provider"]) == (SECRET_PROMPT, "fake-model-1", "fake")
    assert done["cost_minor"] == 4 and isinstance(done["cost_minor"], int)
    assert done["currency"] == "USD" and done["output_text"] == f"copy for {SECRET_PROMPT}"
    # The ledger keeps the exact figure, tied to the asset, and the campaign sees it.
    ledger = await pool.fetch("select cost_usd from spend_ledger where studio_asset_id = $1", row["id"])
    assert [r["cost_usd"] for r in ledger] == [Decimal("0.0420")]
    assert await campaigns.spent_usd(c.id, user_id=uid) == Decimal("0.0420")
    # Running it again does nothing: it is no longer generating.
    assert await service.run(user_id=uid, asset_id=row["id"], adapters=(fake,),
                             spend_factory=_spend, out_dir=tmp_path) is None
    assert len(fake.calls) == 1
    assert [a["id"] for a in await studio_assets.campaign_creative(c.id, user_id=uid)] == [row["id"]]


async def test_a_failure_keeps_its_spend(pool, tmp_path):
    from marketer.studio import service

    uid = await _user(pool)
    fake = FakeAdapter("image", cost="1.005", fail_after_spend=True)
    row = await service.submit(user_id=uid, kind="image", prompt="x", adapters=(fake,))
    failed = await service.run(user_id=uid, asset_id=row["id"], adapters=(fake,),
                               spend_factory=_spend, out_dir=tmp_path)
    assert failed["status"] == "failed" and failed["cost_minor"] == 101
    assert failed["error"] == "generation failed: RuntimeError"


async def test_a_spent_budget_refuses_more(pool):
    from marketer.repos import campaigns
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Small", budget_usd=Decimal("0.05"))
    fake = FakeAdapter("copy", cost="0.05")
    row = await service.submit(user_id=uid, kind="copy", prompt="x", campaign_id=c.id, adapters=(fake,))
    await service.run(user_id=uid, asset_id=row["id"], adapters=(fake,), spend_factory=_spend,
                      out_dir=Path("/tmp"))
    with pytest.raises(service.BudgetSpent):
        await service.submit(user_id=uid, kind="copy", prompt="y", campaign_id=c.id, adapters=(fake,))


async def test_one_account_cannot_reach_anothers_campaign_or_asset(pool, tmp_path):
    from marketer.repos import campaigns, studio_assets
    from marketer.studio import service

    owner, other = await _user(pool), await _user(pool)
    c = await campaigns.create(user_id=owner, name="Mine", budget_usd=Decimal("10"))
    fake = FakeAdapter("image")
    mine = await service.submit(user_id=owner, kind="image", prompt="x", campaign_id=c.id, adapters=(fake,))
    await service.run(user_id=owner, asset_id=mine["id"], adapters=(fake,), spend_factory=_spend,
                      out_dir=tmp_path)

    with pytest.raises(service.StudioNotFound):
        await service.submit(user_id=other, kind="image", prompt="x", campaign_id=c.id, adapters=(fake,))
    with pytest.raises(service.StudioNotFound):
        await service.submit(user_id=other, kind="image", prompt="x", variant_of=mine["id"],
                             adapters=(fake,))
    with pytest.raises(service.StudioNotFound):
        await service.submit(user_id=other, kind="video", prompt="x", source_asset_id=mine["id"],
                             adapters=(FakeAdapter("video"),))
    assert await studio_assets.get(mine["id"], user_id=other) is None
    assert await studio_assets.list_for_user(other) == []
    assert await studio_assets.list_for_user(other, campaign_id=c.id) == []
    assert await studio_assets.family(mine["id"], user_id=other) == []
    assert await studio_assets.campaign_creative(c.id, user_id=other) == []
    assert await service.run(user_id=other, asset_id=mine["id"], adapters=(fake,),
                             spend_factory=_spend, out_dir=tmp_path) is None
    niche = await _niche(pool, other)
    job = await _posted_job(pool, other, niche)
    assert await studio_assets.link_post(mine["id"], user_id=other, job_id=job) is None
    # The owner cannot link someone else's video either.
    with pytest.raises(studio_assets.LinkRefused):
        await studio_assets.link_post(mine["id"], user_id=owner, job_id=job)


async def test_linking_a_post_publishes_the_asset_without_its_prompt(pool, tmp_path):
    from marketer.repos import campaigns, studio_assets
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Launch", budget_usd=Decimal("10"))
    fake = FakeAdapter("copy")
    base = await service.submit(user_id=uid, kind="copy", prompt=SECRET_PROMPT, campaign_id=c.id,
                                adapters=(fake,))
    await service.run(user_id=uid, asset_id=base["id"], adapters=(fake,), spend_factory=_spend,
                      out_dir=tmp_path)
    var = await service.submit(user_id=uid, kind="copy", prompt=SECRET_PROMPT + " v2",
                               campaign_id=c.id, variant_of=base["id"], adapters=(fake,))
    await service.run(user_id=uid, asset_id=var["id"], adapters=(fake,), spend_factory=_spend,
                      out_dir=tmp_path)
    niche = await _niche(pool, uid)
    job = await _posted_job(pool, uid, niche)
    unposted = await pool.fetchval(
        "insert into jobs (user_id, niche_id, platform) values ($1, $2, 'tiktok') returning id",
        uid, niche)
    with pytest.raises(studio_assets.LinkRefused):
        await studio_assets.link_post(var["id"], user_id=uid, job_id=unposted)

    await pool.execute("delete from admetos_outbox where org_id = $1", ORG)
    linked = await studio_assets.link_post(var["id"], user_id=uid, job_id=job)
    assert linked["job_id"] == job and linked["published_at"] is not None
    await studio_assets.link_post(var["id"], user_id=uid, job_id=job)  # once is news
    rows = await pool.fetch("select envelope from admetos_outbox where org_id = $1", ORG)
    assert len(rows) == 1
    env = json.loads(rows[0]["envelope"])
    jsonschema.validate(env, SCHEMA)
    assert env["type"] == "com.admetos.marketer.asset.published"
    assert env["subject"] == f"urn:admetos:marketer:asset:{var['id']}"
    raw = json.dumps(env)
    assert SECRET_PROMPT not in raw and "Falcon" not in raw and "copy for" not in raw
    assert {(link["rel"], link["urn"]) for link in env["data"]["links"]} == {
        ("part_of", f"urn:admetos:marketer:campaign:{c.id}"),
        ("from", f"urn:admetos:marketer:asset:{base['id']}"),
    }


async def test_variants_are_graded_from_post_metrics(pool, tmp_path):
    from marketer.repos import studio_assets
    from marketer.studio import service, variants

    uid = await _user(pool)
    niche = await _niche(pool, uid)
    fake = FakeAdapter("image")
    ids = []
    base = None
    for i, (imp, likes) in enumerate([(5000, 500), (5000, 200), (500, 400)]):
        row = await service.submit(user_id=uid, kind="image", prompt=f"p{i}", variant_of=base,
                                   adapters=(fake,))
        await service.run(user_id=uid, asset_id=row["id"], adapters=(fake,), spend_factory=_spend,
                          out_dir=tmp_path)
        base = base or row["id"]
        job = await _posted_job(pool, uid, niche, f"ayr_{i}")
        await studio_assets.link_post(row["id"], user_id=uid, job_id=job)
        await pool.execute(
            """insert into post_metrics (user_id, job_id, provider_post_id, platform, impressions,
                   likes, raw) values ($1, $2, $3, 'tiktok', $4, $5, '{}'::jsonb)""",
            uid, job, f"ayr_{i}", imp, likes)
        ids.append(str(row["id"]))
    fam = await studio_assets.family(base, user_id=uid)
    assert {str(r["id"]) for r in fam} == set(ids)
    from backend.routes.studio import _family

    graded = {v["id"]: v["grade"] for v in _family(fam)["variants"]}
    # The third has too small a sample to count, so it is undecided.
    assert graded == {ids[0]: "winning", ids[1]: "losing", ids[2]: "undecided"}
    await studio_assets.set_verdicts(uid, graded)
    assert (await studio_assets.get(base, user_id=uid))["verdict"] == "winning"
    assert variants.MIN_EXPOSURES == 1000


async def test_a_media_output_downloads_through_the_library_for_its_owner_only(pool, tmp_path,
                                                                             monkeypatch):
    """A ready image is filed in the media library; the library's media route
    serves its bytes to the owner and answers 404 to any other account."""
    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    from backend.auth import AuthCtx
    from backend.routes import library
    from backend.routes.studio import _out
    from marketer.repos import studio_assets
    from marketer.services import object_storage
    from marketer.studio import service

    monkeypatch.setattr(object_storage, "enabled", lambda: False)
    owner, other = await _user(pool), await _user(pool)
    fake = FakeAdapter("image")
    row = await service.submit(user_id=owner, kind="image", prompt="a lighthouse", adapters=(fake,))
    done = await service.run(user_id=owner, asset_id=row["id"], adapters=(fake,),
                             spend_factory=_spend, out_dir=tmp_path)
    media_id = done["media_asset_id"]
    assert done["status"] == "ready" and media_id is not None
    out = _out(done)
    assert out.has_file and out.media_url == f"/api/v1/library/{media_id}/media"
    lib = await pool.fetchrow("select user_id, kind, content_type from media_assets where id = $1",
                              media_id)
    assert (lib["user_id"], lib["kind"], lib["content_type"]) == (owner, "keyframe", "image/png")

    resp = await library.get_asset_media(media_id, ctx=AuthCtx(user_id=owner, email="o@x"))
    assert isinstance(resp, FileResponse) and Path(resp.path).read_bytes() == b"fake"
    with pytest.raises(HTTPException) as e:
        await library.get_asset_media(media_id, ctx=AuthCtx(user_id=other, email="x@x"))
    assert e.value.status_code == 404
    # The other account cannot read the asset either, so it never learns the id.
    assert await studio_assets.get(row["id"], user_id=other) is None

    # Copy has no file: nothing is filed and there is no media_url.
    copy = FakeAdapter("copy")
    c = await service.submit(user_id=owner, kind="copy", prompt="x", adapters=(copy,))
    c = await service.run(user_id=owner, asset_id=c["id"], adapters=(copy,), spend_factory=_spend,
                          out_dir=tmp_path)
    assert c["media_asset_id"] is None and _out(c).media_url is None


async def test_concurrent_generations_cannot_overspend_a_campaign(pool, tmp_path):
    """Ten generations at once against a campaign with room for three: the
    reservation admits exactly three, a failure releases its hold, and a
    finished one settles to its actual cost."""
    import asyncio

    from marketer.repos import campaigns
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Nearly spent", budget_usd=Decimal("1.00"))
    # $0.85 already landed: $0.15 of room.
    spent = FakeAdapter("copy", cost="0.85")
    first = await service.submit(user_id=uid, kind="copy", prompt="x", campaign_id=c.id,
                                 adapters=(spent,))
    await service.run(user_id=uid, asset_id=first["id"], adapters=(spent,), spend_factory=_spend,
                      out_dir=tmp_path)
    assert first["reserved_minor"] == 85

    fake = FakeAdapter("copy", cost="0.05")

    async def one(i: int):
        try:
            return await service.submit(user_id=uid, kind="copy", prompt=f"p{i}", campaign_id=c.id,
                                        adapters=(fake,))
        except service.BudgetSpent:
            return None

    results = await asyncio.gather(*(one(i) for i in range(10)))
    admitted = [r for r in results if r is not None]
    assert len(admitted) == 3
    assert all(r["reserved_minor"] == 5 and isinstance(r["reserved_minor"], int) for r in admitted)
    assert (await campaigns.budget_projection(c.id, user_id=uid)).studio_held_minor == 15
    with pytest.raises(service.BudgetSpent):
        await service.submit(user_id=uid, kind="copy", prompt="more", campaign_id=c.id,
                             adapters=(fake,))

    # A failure releases its hold: room for exactly one more.
    from marketer.repos import studio_assets

    await studio_assets.fail(admitted[0]["id"], user_id=uid, error="x", cost_minor=0)
    assert (await campaigns.budget_projection(c.id, user_id=uid)).studio_held_minor == 10
    again = await service.submit(user_id=uid, kind="copy", prompt="again", campaign_id=c.id,
                                 adapters=(fake,))
    with pytest.raises(service.BudgetSpent):
        await service.submit(user_id=uid, kind="copy", prompt="more", campaign_id=c.id,
                             adapters=(fake,))

    # Finishing settles the hold to the actual cost (cheaper than estimated).
    cheap = FakeAdapter("copy", cost="0.02")
    done = await service.run(user_id=uid, asset_id=again["id"], adapters=(cheap,),
                             spend_factory=_spend, out_dir=tmp_path)
    assert done["reserved_minor"] == 0 and done["cost_minor"] == 2
    assert (await campaigns.budget_projection(c.id, user_id=uid)).studio_held_minor == 10
    # Landed 0.87 + held 0.10 = 0.97: room for 3 cents, not 5.
    with pytest.raises(service.BudgetSpent):
        await service.submit(user_id=uid, kind="copy", prompt="more", campaign_id=c.id,
                             adapters=(fake,))
    tiny = FakeAdapter("copy", cost="0.03")
    assert (await service.submit(user_id=uid, kind="copy", prompt="last", campaign_id=c.id,
                                 adapters=(tiny,)))["reserved_minor"] == 3


async def test_spend_landing_mid_generation_is_not_counted_twice(pool, tmp_path):
    """While a generation runs, the part of its estimate already in the
    ledger is counted once, as landed spend, not again as a hold."""
    from marketer.repos import campaigns
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Mid", budget_usd=Decimal("1.00"))
    fake = FakeAdapter("copy", cost="0.40")
    row = await service.submit(user_id=uid, kind="copy", prompt="x", campaign_id=c.id,
                               adapters=(fake,))
    spend = await _spend(uid, row["id"])
    await spend.log(provider="fake", sku="fake", units=Decimal(1), cost_usd=Decimal("0.30"))
    assert await campaigns.spent_usd(c.id, user_id=uid) == Decimal("0.30")
    assert (await campaigns.budget_projection(c.id, user_id=uid)).studio_held_minor == 10


async def test_a_charge_cannot_land_between_the_reads_of_an_admission(pool, tmp_path):
    """The old admission read landed spend and holds in two statements; a
    charge landing between them counted as neither. Now admission reads one
    snapshot under the campaign row lock, and a charge takes the same lock
    before it writes, so the charge waits for the admission to finish and the
    next admission sees it, and refuses once the budget is reached."""
    import asyncio

    from marketer.repos import campaigns
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Edge", budget_usd=Decimal("1.00"))
    full = FakeAdapter("copy", cost="1.00")
    a = await service.submit(user_id=uid, kind="copy", prompt="x", campaign_id=c.id,
                             adapters=(full,))
    assert a["reserved_minor"] == 100
    spend = await _spend(uid, a["id"])

    # An admission is mid-read: it holds the campaign row lock.
    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        await conn.execute("select 1 from campaigns where id = $1 for update", c.id)
        landed_first = await campaigns.spent_usd(c.id, user_id=uid)
        charge = asyncio.create_task(spend.log(provider="fake", sku="fake", units=Decimal(1),
                                               cost_usd=Decimal("1.00")))
        await asyncio.sleep(0.3)
        assert not charge.done()  # the charge waits for the lock
        proj = await campaigns.budget_projection(c.id, user_id=uid, conn=conn)
        # Both reads inside the lock agree: nothing landed, the whole estimate held.
        assert landed_first == proj.spent_usd == Decimal("0")
        assert proj.studio_held_minor == 100
        await tx.commit()
    await asyncio.wait_for(charge, 5)

    # The charge counts once, as spend; the hold it matched is gone.
    proj = await campaigns.budget_projection(c.id, user_id=uid)
    assert (proj.spent_usd, proj.studio_held_minor) == (Decimal("1.00"), 0)
    with pytest.raises(service.BudgetSpent):
        await service.submit(user_id=uid, kind="copy", prompt="y", campaign_id=c.id,
                             adapters=(FakeAdapter("copy", cost="0.01"),))


async def test_charges_racing_admissions_never_open_room(pool, tmp_path):
    """A charge landing at the same moment as a burst of admissions: whichever
    order they run in, a budget fully held by one generation admits nothing."""
    import asyncio

    from marketer.repos import campaigns
    from marketer.studio import service

    uid = await _user(pool)
    small = FakeAdapter("copy", cost="0.01")
    for _ in range(15):
        c = await campaigns.create(user_id=uid, name="Race", budget_usd=Decimal("1.00"))
        a = await service.submit(user_id=uid, kind="copy", prompt="x", campaign_id=c.id,
                                 adapters=(FakeAdapter("copy", cost="1.00"),))
        spend = await _spend(uid, a["id"])

        async def admit(i: int, cid=c.id):
            try:
                return await service.submit(user_id=uid, kind="copy", prompt=f"p{i}",
                                            campaign_id=cid, adapters=(small,))
            except service.BudgetSpent:
                return None

        results = await asyncio.gather(
            spend.log(provider="fake", sku="fake", units=Decimal(1), cost_usd=Decimal("1.00")),
            *(admit(i) for i in range(6)))
        assert [r for r in results[1:] if r is not None] == []


async def _article_campaign(pool, uid, budget: str):
    from marketer.models import Campaign
    from marketer.repos import campaigns

    niche = await _niche(pool, uid)
    c = await campaigns.create(user_id=uid, name="Mixed", budget_usd=Decimal(budget))
    await campaigns.add_item(campaign_id=c.id, user_id=uid, kind="article", ref_id=niche,
                             cadence_per_week=7)
    await campaigns.set_status(c.id, user_id=uid, status="running")
    camp = await campaigns.get(c.id, user_id=uid)
    assert isinstance(camp, Campaign)
    return camp


async def _committed(campaign_id, uid) -> int:
    from marketer.config import settings
    from marketer.repos import campaigns

    proj = await campaigns.budget_projection(campaign_id, user_id=uid)
    return proj.committed_minor(Decimal(str(settings.campaign_est_cost_per_piece_usd)))


@pytest.mark.parametrize("studio_first", [True, False])
async def test_a_studio_reservation_between_the_runners_projection_and_its_insert(
        pool, monkeypatch, studio_first):
    """The runner projects, then a Studio generation reserves, then the runner
    inserts its piece (or the other way round). Both go through the one
    admission under the campaign lock, so whichever comes second is refused
    and the total never exceeds the budget."""
    from marketer.config import settings
    from marketer.repos import articles as articles_repo
    from marketer.repos import feature_flags
    from marketer.services import campaign_runner
    from marketer.studio import service

    async def allowed(_flag):
        return True

    monkeypatch.setattr(feature_flags, "allowed", allowed)
    monkeypatch.setattr(settings, "allow_unbilled_usage", True)
    monkeypatch.setattr(settings, "campaign_est_cost_per_piece_usd", 2.50)
    uid = await _user(pool)
    camp = await _article_campaign(pool, uid, "5.00")  # room for one $2.50 piece + $2.50
    studio = FakeAdapter("copy", cost="3.00")  # $3.00: fits alone, not beside a piece
    outcome: dict[str, object] = {}

    async def studio_submit():
        try:
            outcome["studio"] = await service.submit(
                user_id=uid, kind="copy", prompt="x", campaign_id=camp.id, adapters=(studio,))
        except service.BudgetSpent:
            outcome["studio"] = None

    async def spawn_article(user_id, niche_id, campaign_id):
        # The runner has projected room. Now the Studio lands first, or after.
        if studio_first:
            await studio_submit()
        await articles_repo.create(user_id=user_id, niche_id=niche_id, campaign_id=campaign_id)
        if not studio_first:
            await studio_submit()

    result = await campaign_runner.run_campaign_tick(camp, spawn_article=spawn_article)
    assert await _committed(camp.id, uid) <= 500
    if studio_first:
        assert outcome["studio"] is not None and result["spawned"] == []
    else:
        assert outcome["studio"] is None and len(result["spawned"]) == 1


async def test_a_retry_admits_through_the_campaign_budget(pool, monkeypatch):
    """A failed campaign piece requeued by a retry holds the budget again, so
    a retry is refused when the campaign has no room."""
    from marketer.config import settings
    from marketer.repos import articles as articles_repo
    from marketer.repos import campaigns
    from marketer.studio import service

    monkeypatch.setattr(settings, "campaign_est_cost_per_piece_usd", 2.50)
    uid = await _user(pool)
    camp = await _article_campaign(pool, uid, "5.00")
    niche = (await campaigns.list_items(camp.id, user_id=uid))[0].ref_id
    art = await articles_repo.create(user_id=uid, niche_id=niche, campaign_id=camp.id)
    await pool.execute("update articles set status = 'failed' where id = $1", art.id)
    await service.submit(user_id=uid, kind="copy", prompt="x", campaign_id=camp.id,
                         adapters=(FakeAdapter("copy", cost="3.00"),))
    with pytest.raises(campaigns.BudgetSpent):
        await articles_repo.claim_for_retry(art.id, user_id=uid)
    assert (await articles_repo.get(art.id, user_id=uid)).status.value == "failed"
    assert await _committed(camp.id, uid) <= 500


async def test_a_worker_that_starts_after_its_hold_lapsed_never_spends(pool, tmp_path):
    """Admission at 10:00, worker only at 10:31: the unclaimed hold lapsed and
    another generation took the room. The late worker must not call the
    provider; it finds its asset expired, with nothing charged."""
    from marketer.repos import campaigns, studio_assets
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Late", budget_usd=Decimal("1.00"))
    late = FakeAdapter("copy", cost="1.00")
    a = await service.submit(user_id=uid, kind="copy", prompt="a", campaign_id=c.id,
                             adapters=(late,))
    await pool.execute(
        "update studio_assets set created_at = now() - interval '31 minutes' where id = $1", a["id"])
    other = FakeAdapter("copy", cost="1.00")
    b = await service.submit(user_id=uid, kind="copy", prompt="b", campaign_id=c.id,
                             adapters=(other,))
    assert b["reserved_minor"] == 100

    gone = await service.run(user_id=uid, asset_id=a["id"], adapters=(late,),
                             spend_factory=_spend, out_dir=tmp_path)
    assert late.calls == []
    assert gone["status"] == "failed" and gone["error"].startswith("expired")
    assert (gone["cost_minor"], gone["reserved_minor"]) == (0, 0)
    assert await pool.fetchval("select count(*) from spend_ledger where studio_asset_id = $1",
                               a["id"]) == 0
    # The one that holds the room still runs.
    done = await service.run(user_id=uid, asset_id=b["id"], adapters=(other,),
                             spend_factory=_spend, out_dir=tmp_path)
    assert done["status"] == "ready" and len(other.calls) == 1
    assert await campaigns.spent_usd(c.id, user_id=uid) == Decimal("1.00")
    # Running the expired one again does nothing.
    assert await studio_assets.claim(a["id"], user_id=uid) is None


async def test_a_claimed_hold_does_not_lapse_while_the_worker_runs(pool):
    """Once a worker has claimed its asset, its hold lasts however long ago it
    was admitted, so nobody else can take that room mid-generation. Only a
    crashed worker's hold lapses, well past the worker's timeout."""
    from marketer.repos import campaigns, studio_assets
    from marketer.studio import service

    uid = await _user(pool)
    c = await campaigns.create(user_id=uid, name="Slow", budget_usd=Decimal("1.00"))
    full = FakeAdapter("copy", cost="1.00")
    a = await service.submit(user_id=uid, kind="copy", prompt="a", campaign_id=c.id,
                             adapters=(full,))
    assert await studio_assets.claim(a["id"], user_id=uid) == "claimed"
    assert await studio_assets.claim(a["id"], user_id=uid) is None  # one worker only
    await pool.execute(
        "update studio_assets set created_at = now() - interval '2 hours' where id = $1", a["id"])
    with pytest.raises(service.BudgetSpent):
        await service.submit(user_id=uid, kind="copy", prompt="b", campaign_id=c.id,
                             adapters=(full,))
    # A worker that crashed 31 minutes after starting no longer holds the room.
    await pool.execute(
        "update studio_assets set started_at = now() - interval '31 minutes' where id = $1", a["id"])
    assert (await service.submit(user_id=uid, kind="copy", prompt="c", campaign_id=c.id,
                                 adapters=(full,)))["reserved_minor"] == 100
