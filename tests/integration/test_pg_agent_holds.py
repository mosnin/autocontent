"""An Admetos agent acting on an account, against real Postgres, through the
real auth path: it cannot release or loosen the holds a person keeps on the
account (approval before posting, the approval inbox, spend caps), and what
it makes, spends and does on ads is recorded as the agent's.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import os
import time
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from marketer import admetos

from ..admetos_fake_issuer import DROP, ISSUER, FakeIssuer, enable

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)

AGENT = "agt_holds"


@pytest.fixture
async def pool():
    from marketer import actor, db

    db._pool = None
    p = await db.get_pool()
    yield p
    actor.bind(None)
    uids = [r["id"] for r in await p.fetch(
        "select id from users where email like '%@holds-it.test'")]
    async with p.acquire() as conn:
        for table in ("spend_ledger", "ad_actions_log", "ad_accounts", "personal_access_tokens", "gatekeeper_intents", "image_posts",
                      "jobs", "campaigns", "niches"):
            await conn.execute(f"delete from {table} where user_id = any($1::text[])", uids)
        await conn.execute("delete from admetos_identities where user_id = any($1::text[])", uids)
        await conn.execute("delete from users where id = any($1::text[])", uids)


async def _account(pool) -> tuple[str, str]:
    uid, org = f"u_{uuid4().hex[:10]}", f"org_{uuid4().hex[:8]}"
    await pool.execute("insert into users (id, email, admetos_org_id) values ($1, $2, $3)",
                       uid, f"{uid}@holds-it.test", org)
    # Pin the identity to the account's org where identities carry one
    # (per-org accounts); before that an identity has no org of its own.
    pinned = await pool.fetchval(
        """select exists (select 1 from information_schema.columns
            where table_name = 'admetos_identities' and column_name = 'org_id')""")
    if pinned:
        await pool.execute("""insert into admetos_identities (issuer, subject, user_id, org_id)
                              values ($1, $2, $3, $4)""", ISSUER, f"s-{uid}", uid, org)
    else:
        await pool.execute("insert into admetos_identities (issuer, subject, user_id) values ($1, $2, $3)",
                           ISSUER, f"s-{uid}", uid)
    return uid, org


async def _niche(pool, uid: str, *, approve: bool = True) -> str:
    return str(await pool.fetchval(
        """insert into niches (user_id, title, description, target_audience, visual_style, voice,
               target_duration_sec, scene_count, posting_windows, platforms,
               daily_spend_cap_usd, approve_before_post)
           values ($1, 't', 'd', 'a', 'v', 'onyx', 30, 2, '[]'::jsonb, '{tiktok}', 5.0, $2)
           returning id""", uid, approve))


def _tokens(issuer: FakeIssuer, uid: str, org: str):
    now = int(time.time())
    short = {"exp": now + 300, "iat": now}
    org_claim = {"id": org, "slug": "acme", "name": "Acme"}

    def person() -> str:
        return issuer.access_token(sub=f"s-{uid}", scope="openid context:read context:write",
                                   org={**org_claim, "role": "member"}, **short)

    def agent() -> str:
        return issuer.access_token(
            aud=admetos.APP_AUDIENCE, sub=f"agent:{AGENT}", org={**org_claim, "role": "agent"},
            agent={"id": AGENT, "name": "scout"}, app="govern",
            scope="context:read context:write", sid=DROP, **short)

    return person, agent


async def _client(monkeypatch):
    from backend.main import create_app
    from backend.rate_limit import limiter

    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    limiter._storage.reset()
    return issuer, httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()),
                                     base_url="http://test")


def h(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


async def test_an_agent_cannot_release_or_loosen_a_persons_holds(pool, monkeypatch):
    import sys
    import types

    from marketer.repos import gatekeeper, image_posts, jobs

    spawned: list[tuple] = []

    class _Function:
        @staticmethod
        def from_name(app: str, func: str):
            return _Function()

        def spawn(self, *args):
            spawned.append(args)

    fake_modal = types.ModuleType("modal")
    fake_modal.Function = _Function  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    uid, org = await _account(pool)
    niche = await _niche(pool, uid)
    job = (await jobs.create(user_id=uid, niche_id=niche, platform="tiktok")).id
    post = (await image_posts.create(user_id=uid, niche_id=niche))["id"]
    await pool.execute(
        """update jobs set status = 'awaiting_approval',
               payload = jsonb_set(payload, '{status}', '"awaiting_approval"') where id = $1""", job)
    await pool.execute("update image_posts set status = 'awaiting_approval' where id = $1", post)
    intent = await gatekeeper.record_intent(
        user_id=uid, capability="ads.budget", summary="Raise the budget", params={},
        simulated={})

    issuer, client = await _client(monkeypatch)
    person, agent = _tokens(issuer, uid, org)
    async with client:
        # Posts held for approval stay held.
        for path in (f"/api/v1/jobs/{job}/approve", f"/api/v1/image-posts/{post}/approve"):
            res = await client.post(path, headers=h(agent()))
            assert res.status_code == 403, (path, res.text)
        assert await pool.fetchval("select status from jobs where id = $1", job) == "awaiting_approval"
        assert await pool.fetchval(
            "select status from image_posts where id = $1", post) == "awaiting_approval"
        assert spawned == []

        # The approval inbox is decided by a person, one at a time or in bulk.
        res = await client.post(f"/api/v1/gatekeeper/intents/{intent['id']}/decide",
                                json={"approved": True}, headers=h(agent()))
        assert res.status_code == 403, res.text
        res = await client.post("/api/v1/gatekeeper/intents/decide",
                                json={"intent_ids": [str(intent["id"])], "approved": True},
                                headers=h(agent()))
        assert res.status_code == 403, res.text
        assert await pool.fetchval(
            "select status from gatekeeper_intents where id = $1", intent["id"]) == "pending"

        # A niche's holds can be tightened by an agent, never loosened.
        res = await client.put(f"/api/v1/niches/{niche}", json={"approve_before_post": False},
                               headers=h(agent()))
        assert res.status_code == 403, res.text
        res = await client.put(f"/api/v1/niches/{niche}", json={"daily_spend_cap_usd": "50"},
                               headers=h(agent()))
        assert res.status_code == 403, res.text
        res = await client.put(f"/api/v1/niches/{niche}", json={"daily_spend_cap_usd": "2"},
                               headers=h(agent()))
        assert res.status_code == 200, res.text
        row = await pool.fetchrow(
            "select approve_before_post, daily_spend_cap_usd from niches where id = $1::uuid", niche)
        assert row["approve_before_post"] is True and row["daily_spend_cap_usd"] == Decimal("2")

        # So can an ad account's: caps come down and the kill switch goes on.
        account = await pool.fetchval(
            """insert into ad_accounts (user_id, platform, daily_cap_usd, monthly_cap_usd, killswitch)
               values ($1, 'meta_ads', 10, 100, true) returning id""", uid)
        gov = f"/api/v1/ads/accounts/{account}/governance"
        for loosen in ({"killswitch": False}, {"daily_cap_usd": "50"},
                       {"monthly_cap_usd": None}):
            res = await client.patch(gov, json=loosen, headers=h(agent()))
            assert res.status_code == 403, (loosen, res.text)
        res = await client.patch(gov, json={"daily_cap_usd": "5", "killswitch": True},
                                 headers=h(agent()))
        assert res.status_code == 200, res.text
        acc = await pool.fetchrow(
            "select daily_cap_usd, monthly_cap_usd, killswitch from ad_accounts where id = $1", account)
        assert (acc["daily_cap_usd"], acc["monthly_cap_usd"], acc["killswitch"]) == (
            Decimal("5"), Decimal("100"), True)
        logged = await pool.fetchrow(
            """select actor, actor_email, agent_id from ad_actions_log
                where user_id = $1 and action = 'account.governance'""", uid)
        assert dict(logged) == {"actor": "agent", "actor_email": "", "agent_id": AGENT}

        # A personal token would act as the person with no agent on it.
        res = await client.post("/api/v1/tokens", json={"name": "mine"}, headers=h(agent()))
        assert res.status_code == 403, res.text
        assert await pool.fetchval(
            "select count(*) from personal_access_tokens where user_id = $1", uid) == 0

        # The account's spend cap is the person's to set.
        res = await client.patch("/api/v1/users/me", json={"global_daily_cap_usd": "500"},
                                 headers=h(agent()))
        assert res.status_code == 403, res.text
        res = await client.patch("/api/v1/users/me", json={"global_daily_cap_usd": "500"},
                                 headers=h(person()))
        assert res.status_code == 200, res.text
        res = await client.put(f"/api/v1/niches/{niche}", json={"approve_before_post": False},
                               headers=h(person()))
        assert res.status_code == 200, res.text


async def test_what_an_agent_makes_spends_and_does_is_the_agents(pool, monkeypatch):
    from marketer import actor
    from marketer.models import SpendEntry
    from marketer.repos import ad_actions, jobs, spend

    uid, org = await _account(pool)
    niche = await _niche(pool, uid, approve=False)
    issuer, client = await _client(monkeypatch)
    person, agent = _tokens(issuer, uid, org)
    async with client:
        made = []
        for token in (agent(), person()):
            res = await client.post("/api/v1/campaigns", json={"name": "Spring", "budget_usd": "10"},
                                    headers=h(token))
            assert res.status_code == 201, res.text
            made.append(res.json()["id"])
    by_agent, by_person = made
    assert await pool.fetchval(
        "select agent_id from campaigns where id = $1::uuid", by_agent) == AGENT
    assert await pool.fetchval(
        "select agent_id from campaigns where id = $1::uuid", by_person) is None

    # A job the agent's request made is charged to the agent when a worker
    # (which acts for no one) records its spend later.
    actor.bind(AGENT, "scout")
    job = await jobs.create(user_id=uid, niche_id=niche, platform="tiktok")
    entry = await ad_actions.record(user_id=uid, action="budget.increase", actor="user",
                                    actor_email=f"{uid}@holds-it.test")
    actor.bind(None)
    assert await pool.fetchval("select agent_id from jobs where id = $1", job.id) == AGENT
    await spend.record(SpendEntry(user_id=uid, niche_id=niche, job_id=job.id, provider="openai",
                                  sku="tts-1-hd", units=Decimal("1"), cost_usd=Decimal("0.01")))
    assert await pool.fetchval(
        "select agent_id from spend_ledger where job_id = $1", job.id) == AGENT

    # The ads audit log names the agent, never the person whose account it is.
    assert (entry.actor, entry.actor_email, entry.agent_id) == ("agent", "", AGENT)
    mine = await ad_actions.record(user_id=uid, action="budget.decrease", actor="user",
                                   actor_email=f"{uid}@holds-it.test")
    assert (mine.actor, mine.agent_id) == ("user", None)


async def test_a_hold_a_person_sets_meanwhile_is_not_undone(pool, monkeypatch):
    """The agent's check reads the row before it writes. A person tightening
    in between must win: the write itself refuses to loosen."""
    from marketer.repos import ads as ads_repo
    from marketer.repos import niches as niches_repo

    uid, org = await _account(pool)
    niche = await _niche(pool, uid, approve=False)
    account = await pool.fetchval(
        """insert into ad_accounts (user_id, platform, daily_cap_usd, killswitch)
           values ($1, 'meta_ads', 10, false) returning id""", uid)
    # What the agent's check saw, before the person acted.
    stale_niche = await niches_repo.get(niche, user_id=uid)
    stale_account = await ads_repo.get_account(account, user_id=uid)
    await pool.execute("update niches set approve_before_post = true, daily_spend_cap_usd = 1 "
                       "where id = $1::uuid", niche)
    await pool.execute("update ad_accounts set killswitch = true, daily_cap_usd = 2 where id = $1", account)

    calls = {"niche": 0, "account": 0}
    real_get, real_get_account = niches_repo.get, ads_repo.get_account

    async def get_niche(niche_id, *, user_id):
        calls["niche"] += 1
        return stale_niche if calls["niche"] == 1 else await real_get(niche_id, user_id=user_id)

    async def get_account(account_id, *, user_id):
        calls["account"] += 1
        return stale_account if calls["account"] == 1 else await real_get_account(account_id, user_id=user_id)

    issuer, client = await _client(monkeypatch)
    _person, agent = _tokens(issuer, uid, org)
    async with client:
        for body in ({"approve_before_post": False}, {"daily_spend_cap_usd": "5"}):
            calls["niche"] = 0
            monkeypatch.setattr(niches_repo, "get", get_niche)
            res = await client.put(f"/api/v1/niches/{niche}", json=body, headers=h(agent()))
            assert res.status_code == 403, (body, res.text)
        for body in ({"killswitch": False}, {"daily_cap_usd": "5"}, {"daily_cap_usd": None}):
            calls["account"] = 0
            monkeypatch.setattr(ads_repo, "get_account", get_account)
            res = await client.patch(f"/api/v1/ads/accounts/{account}/governance", json=body,
                                     headers=h(agent()))
            assert res.status_code == 403, (body, res.text)
    row = await pool.fetchrow(
        "select approve_before_post, daily_spend_cap_usd from niches where id = $1::uuid", niche)
    assert (row["approve_before_post"], row["daily_spend_cap_usd"]) == (True, Decimal("1"))
    acc = await pool.fetchrow("select killswitch, daily_cap_usd from ad_accounts where id = $1", account)
    assert (acc["killswitch"], acc["daily_cap_usd"]) == (True, Decimal("2"))


def _niche_body(**over) -> dict:
    return {"title": "t", "description": "d", "target_audience": "a", "hashtags": [],
            "visual_style": "v", "voice": "onyx", "target_duration_sec": 30, "scene_count": 2,
            "posting_windows": [], "platforms": ["tiktok"], **over}


async def test_a_niche_an_agent_makes_starts_under_the_persons_holds(pool, monkeypatch):
    """Making a new niche is no way around the holds an agent cannot loosen
    on an existing one."""
    uid, org = await _account(pool)
    issuer, client = await _client(monkeypatch)
    person, agent = _tokens(issuer, uid, org)
    async with client:
        # With no cap set by the person yet, the first cap is theirs to set.
        res = await client.post("/api/v1/niches", json=_niche_body(daily_spend_cap_usd="1"),
                                headers=h(agent()))
        assert res.status_code == 403, res.text
        assert await pool.fetchval("select count(*) from niches where user_id = $1", uid) == 0

        await _niche(pool, uid, approve=False)  # the person's niche, cap 5
        for over in ({"daily_spend_cap_usd": "999999.99"},
                     {"daily_spend_cap_usd": "5.01"},
                     {"daily_spend_cap_usd": "1", "approve_before_post": False}):
            res = await client.post("/api/v1/niches", json=_niche_body(**over), headers=h(agent()))
            assert res.status_code == 403, (over, res.text)

        # Within the person's cap it is made, and it waits for approval.
        res = await client.post("/api/v1/niches", json=_niche_body(daily_spend_cap_usd="5"),
                                headers=h(agent()))
        assert res.status_code == 201, res.text
        made = await pool.fetchrow(
            "select approve_before_post, daily_spend_cap_usd from niches where id = $1::uuid",
            res.json()["id"])
        assert (made["approve_before_post"], made["daily_spend_cap_usd"]) == (True, Decimal("5"))

        # The account's own cap bounds it too.
        await pool.execute("update users set global_daily_cap_usd = 3 where id = $1", uid)
        res = await client.post("/api/v1/niches", json=_niche_body(daily_spend_cap_usd="4"),
                                headers=h(agent()))
        assert res.status_code == 403, res.text

        # A person sets whatever they choose.
        res = await client.post("/api/v1/niches",
                                json=_niche_body(daily_spend_cap_usd="50", approve_before_post=False),
                                headers=h(person()))
        assert res.status_code == 201, res.text
        assert res.json()["approve_before_post"] is False
