"""Admetos org and agent lifecycle events against real Postgres, end to end
through /api/v1/admetos/events: an uninstall ends the org's sessions and
refuses its tokens until a sign-in shows Marketer is back; an org deletion
does that for good and maps no account to the org; agent.revoked and
Govern's agent.deleted refuse an agent for good; a Govern status refuses it
until a newer active. Forged and other-org deliveries change nothing.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from marketer import admetos, admetos_bus

from ..admetos_fake_issuer import DROP, NONCE, FakeIssuer, basic_auth, enable
from .test_pg_admetos_members import ORIGIN, FakeBus, _cfg, _post, _secret_for

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)

UNINSTALLED = "com.admetos.accounts.installation.removed"
DELETED = "com.admetos.accounts.organization.deleted"
REVOKED = "com.admetos.accounts.agent.revoked"
STATUS = "com.admetos.govern.agent.status_changed"
GOVERN_DELETED = "com.admetos.govern.agent.deleted"


@pytest.fixture
async def pool():
    from marketer import db

    db._pool = None
    p = await db.get_pool()
    yield p
    async with p.acquire() as conn:
        await conn.execute("delete from admetos_sessions")
        await conn.execute("delete from admetos_identities")
        await conn.execute("delete from users where email like '%@lifecycle-it.test'")
        for table in ("admetos_subscriptions", "admetos_inbound_events", "admetos_org_ends",
                      "admetos_agent_blocks"):
            await conn.execute(f"delete from {table} where org_id like 'lorg_%'")  # noqa: S608
        await conn.execute("delete from admin_audit_log where metadata->>'org' like 'lorg_%'")


def _accounts(type_: str, org: str, **data) -> dict:
    return {
        "specversion": "1.0", "id": f"evt_{uuid4().hex[:10]}", "source": "adm://accounts",
        "type": type_, "time": datetime.now(UTC).isoformat(), "orgid": org,
        "actortype": "system", "actorid": "accounts", "datacontenttype": "application/json",
        "data": {"org": org, **data},
    }


def _govern(type_: str, org: str, agent: str, at: datetime, **data) -> dict:
    return {
        "specversion": "1.0", "id": f"evt_{uuid4().hex[:10]}", "source": "adm://govern",
        "type": type_, "time": at.isoformat(), "orgid": org,
        "subject": f"urn:admetos:govern:agent:{agent}",
        "actortype": "system", "actorid": "govern", "datacontenttype": "application/json",
        "data": {"agentId": agent, **data},
    }


def _org_claim(org: str) -> dict:
    return {"id": org, "slug": "acme", "name": "Acme", "role": "admin"}


async def _sign_in(client, issuer: FakeIssuer, subject: str, org: str):
    return await client.post(
        "/api/v1/auth/admetos/session",
        json={"id_token": issuer.id_token(sub=subject, email=f"{subject}@lifecycle-it.test",
                                          org=_org_claim(org)),
              "access_token": issuer.access_token(sub=subject, org=_org_claim(org),
                                                  iat=int(time.time()) - 5),
              "nonce": NONCE},
        headers={"authorization": basic_auth()},
    )


def _person_token(issuer: FakeIssuer, subject: str, org: str) -> str:
    now = int(time.time())
    return issuer.access_token(sub=subject, iat=now, exp=now + 300,
                               scope="openid context:read context:write", org=_org_claim(org))


def _agent_token(issuer: FakeIssuer, org: str, agent: str) -> str:
    now = int(time.time())
    return issuer.access_token(
        sub=f"agent:{agent}", aud=admetos.APP_AUDIENCE, iat=now, exp=now + 300, sid=DROP,
        org={"id": org, "slug": "acme", "name": "Acme", "role": "agent"},
        agent={"id": agent, "name": "builder"}, client_id="govern-web", app="govern",
        scope="context:read context:write")


async def _world(pool, monkeypatch):
    from backend.main import create_app
    from backend.rate_limit import limiter
    from backend.routes import admetos as admetos_routes

    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    cfg = _cfg()
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: cfg)
    admetos_bus.reset_token_cache()
    limiter._storage.reset()

    async def _no_subscribe(org_id):
        return None
    monkeypatch.setattr(admetos_routes, "_subscribe_org", _no_subscribe)
    bus = FakeBus()
    orgs = [f"lorg_{uuid4().hex[:8]}", f"lorg_{uuid4().hex[:8]}"]
    secrets: dict[tuple[str, str], str] = {}
    for org in orgs:
        result = await admetos_bus.ensure_subscriptions(org, cfg=cfg, send=bus.send, origin=ORIGIN)
        assert result.ok, result.reason
        for t in admetos_bus.LIFECYCLE_TYPES:
            secrets[(org, t)] = _secret_for(org, bus, result.created, t)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test")
    return issuer, orgs, secrets, client


def h(tok: str) -> dict:
    return {"authorization": f"Bearer {tok}"}


async def test_uninstall_and_deletion(pool, monkeypatch):
    issuer, (org, other), secrets, client = await _world(pool, monkeypatch)
    ada, bob = f"usr_{uuid4().hex[:6]}", f"usr_{uuid4().hex[:6]}"
    agent = f"agt_{uuid4().hex[:12]}"
    async with client:
        res = await _sign_in(client, issuer, ada, org)
        assert res.status_code == 200, res.text
        ada_session = res.json()["session_token"]
        res = await _sign_in(client, issuer, bob, other)
        bob_session = res.json()["session_token"]
        assert (await client.get("/api/v1/users/me", headers=h(ada_session))).status_code == 200
        assert (await client.get("/api/v1/users/me", headers=h(_agent_token(issuer, org, agent)))).status_code == 200

        # Another app's uninstall changes nothing.
        res = await _post(client, _accounts(UNINSTALLED, org, appId="operate"), secrets[(org, UNINSTALLED)])
        assert res.status_code == 202 and res.json()["accepted"] is False
        # Forged, signed by another subscription, or signed by the other org: refused.
        uninstall = _accounts(UNINSTALLED, org, appId="marketer")
        assert (await _post(client, uninstall, "whsec_forged")).status_code == 401
        assert (await _post(client, uninstall, secrets[(org, DELETED)])).status_code == 401
        assert (await _post(client, uninstall, secrets[(other, UNINSTALLED)])).status_code == 401
        # Signed by this org but naming the other in data: acknowledged, ignored.
        res = await _post(client, _accounts(UNINSTALLED, org, appId="marketer") | {
            "data": {"org": other, "appId": "marketer"}}, secrets[(org, UNINSTALLED)])
        assert res.json()["accepted"] is False
        assert (await client.get("/api/v1/users/me", headers=h(ada_session))).status_code == 200
        assert await pool.fetchval("select count(*) from admetos_org_ends where org_id = $1", org) == 0

        # The uninstall: the org's session ends, its person and agent tokens are refused.
        res = await _post(client, uninstall, secrets[(org, UNINSTALLED)])
        assert res.status_code == 202 and res.json() == {"accepted": True, "duplicate": False}
        assert (await client.get("/api/v1/users/me", headers=h(ada_session))).status_code == 401
        assert (await client.get("/api/v1/users/me", headers=h(_person_token(issuer, ada, org)))).status_code == 401
        assert (await client.get("/api/v1/users/me", headers=h(_agent_token(issuer, org, agent)))).status_code == 401
        # The other org is untouched; the account stays mapped for a reinstall.
        assert (await client.get("/api/v1/users/me", headers=h(bob_session))).status_code == 200
        assert await pool.fetchval(
            "select u.admetos_org_id from users u join admetos_identities i on i.user_id = u.id "
            "where i.subject = $1", ada) == org
        assert (await _post(client, uninstall, secrets[(org, UNINSTALLED)])).json()["duplicate"] is True

        # A sign-in through the org means Marketer is installed again.
        res = await _sign_in(client, issuer, ada, org)
        assert res.status_code == 200, res.text
        reinstalled = res.json()["session_token"]
        assert (await client.get("/api/v1/users/me", headers=h(reinstalled))).status_code == 200
        assert (await client.get("/api/v1/users/me", headers=h(_agent_token(issuer, org, agent)))).status_code == 200

        # Deletion: for good, and no account stays mapped to the org.
        res = await _post(client, _accounts(DELETED, org), secrets[(org, DELETED)])
        assert res.json() == {"accepted": True, "duplicate": False}
        assert (await client.get("/api/v1/users/me", headers=h(reinstalled))).status_code == 401
        assert (await client.get("/api/v1/users/me", headers=h(_agent_token(issuer, org, agent)))).status_code == 401
        assert await pool.fetchval(
            "select count(*) from users where admetos_org_id = $1", org) == 0
        res = await _sign_in(client, issuer, ada, org)
        assert res.status_code == 403
        # A later uninstall does not downgrade it.
        await _post(client, _accounts(UNINSTALLED, org, appId="marketer"), secrets[(org, UNINSTALLED)])
        assert await pool.fetchval(
            "select reason from admetos_org_ends where org_id = $1", org) == "organization_deleted"
        [audit] = await pool.fetch(
            "select actor_id, target_type, target_id, metadata from admin_audit_log "
            "where action = 'admetos.org.organization_deleted' and target_id = $1", org)
        assert (audit["actor_id"], audit["target_type"]) == ("admetos:accounts", "admetos_org")
        assert json.loads(audit["metadata"])["accounts_unmapped"] == 1
        # Bob, in the other org, still works.
        assert (await client.get("/api/v1/users/me", headers=h(bob_session))).status_code == 200


async def test_agent_blocks(pool, monkeypatch):
    issuer, (org, other), secrets, client = await _world(pool, monkeypatch)
    ada = f"usr_{uuid4().hex[:6]}"
    agent, second = f"agt_{uuid4().hex[:12]}", f"agt_{uuid4().hex[:12]}"
    t0 = datetime.now(UTC)
    async with client:
        assert (await _sign_in(client, issuer, ada, org)).status_code == 200

        async def works(a: str) -> bool:
            res = await client.get("/api/v1/users/me", headers=h(_agent_token(issuer, org, a)))
            return res.status_code == 200

        assert await works(agent)

        # A Govern status blocks; an older active delivered late changes nothing.
        res = await _post(client, _govern(STATUS, org, agent, t0, status="suspended"), secrets[(org, STATUS)])
        assert res.json() == {"accepted": True, "duplicate": False}
        assert not await works(agent)
        await _post(client, _govern(STATUS, org, agent, t0 - timedelta(minutes=5), status="active"),
                    secrets[(org, STATUS)])
        assert not await works(agent)
        # A newer active lifts it.
        await _post(client, _govern(STATUS, org, agent, t0 + timedelta(minutes=1), status="active"),
                    secrets[(org, STATUS)])
        assert await works(agent)

        # Accounts' revocation is for good: Govern saying active does not undo it.
        res = await _post(client, _accounts(REVOKED, org, agentId=agent), secrets[(org, REVOKED)])
        assert res.json()["accepted"] is True
        assert not await works(agent)
        await _post(client, _govern(STATUS, org, agent, t0 + timedelta(minutes=5), status="active"),
                    secrets[(org, STATUS)])
        assert not await works(agent)
        assert await pool.fetchval(
            "select reason from admetos_agent_blocks where org_id = $1 and agent_id = $2", org, agent) == "revoked"

        # Govern's deletion is for good too, and blocks only that agent in that org.
        await _post(client, _govern(GOVERN_DELETED, org, second, t0), secrets[(org, GOVERN_DELETED)])
        assert not await works(second)
        await _post(client, _govern(STATUS, org, second, t0 + timedelta(minutes=5), status="active"),
                    secrets[(org, STATUS)])
        assert not await works(second)
        assert await pool.fetchval(
            "select count(*) from admetos_agent_blocks where org_id = $1", other) == 0

        # Forged, other-org and not-from-Govern deliveries change nothing.
        third = f"agt_{uuid4().hex[:12]}"
        stop = _govern(STATUS, org, third, t0, status="suspended")
        assert (await _post(client, stop, "whsec_forged")).status_code == 401
        assert (await _post(client, stop, secrets[(other, STATUS)])).status_code == 401
        res = await _post(client, stop | {"source": "adm://operate"}, secrets[(org, STATUS)])
        assert res.json()["accepted"] is False
        res = await _post(client, _accounts(REVOKED, org, agentId=third) | {
            "data": {"org": other, "agentId": third}}, secrets[(org, REVOKED)])
        assert res.json()["accepted"] is False
        assert await works(third)

        [audit] = await pool.fetch(
            "select actor_id, target_type from admin_audit_log where action = 'admetos.agent.blocked' "
            "and target_id = $1 and metadata->>'block' = 'revoked'", agent)
        assert (audit["actor_id"], audit["target_type"]) == ("admetos:accounts", "admetos_agent")
