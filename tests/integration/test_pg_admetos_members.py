"""Admetos Accounts membership events against real Postgres, end to end
through /api/v1/admetos/events: a signed member.removed ends the person's
access through that org (sessions, tokens, the org on their account) and is
audited; a replay is a no-op; a wrong signature is 401; another org's event
touches nothing; member.role_changed sets the mirrored role and never maps
an account.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import base64
import json
import os
import time
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from marketer import admetos_bus

from ..admetos_fake_issuer import ISSUER, NONCE, FakeIssuer, basic_auth, enable

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)

URL = "/api/v1/admetos/events"
ORIGIN = "https://marketer.test"


@pytest.fixture
async def pool():
    from marketer import db

    db._pool = None
    p = await db.get_pool()
    yield p
    async with p.acquire() as conn:
        await conn.execute("delete from admetos_sessions")
        await conn.execute("delete from admetos_identities")
        await conn.execute("delete from users where email like '%@members-it.test'")
        await conn.execute("delete from admetos_subscriptions where org_id like 'morg_%'")
        await conn.execute("delete from admetos_inbound_events where org_id like 'morg_%'")
        await conn.execute("delete from admetos_member_removals where org_id like 'morg_%'")


class FakeBus:
    """The Admetos token endpoint and subscriptions API, in memory."""

    def __init__(self):
        self.subs: dict[str, dict] = {}
        self.n = 0

    async def send(self, method, url, **kw):
        if url.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 300})
        if method == "GET":
            return httpx.Response(200, json={"subscriptions": list(self.subs.values())})
        if method == "POST":
            self.n += 1
            sid = f"msub_{self.n}"
            self.subs[sid] = {"id": sid, "filter": kw["json"]["filter"],
                              "endpoint": kw["json"]["endpoint"], "status": "active"}
            return httpx.Response(201, json={"id": sid, "secret": f"whsec_{sid}"})
        if method == "DELETE":
            return httpx.Response(204 if self.subs.pop(url.rsplit("/", 1)[1], None) else 404)
        raise AssertionError(url)


def _cfg() -> admetos_bus.BusConfig:
    return admetos_bus.BusConfig(
        issuer=ISSUER, client_id="marketer-web", client_secret="s",
        events_url="https://events.test", secret_key=base64.b64decode(base64.b64encode(b"k" * 32)))


async def _subscribe(org: str, bus: FakeBus, cfg) -> str:
    """Subscribe an org and return the member subscription's secret."""
    result = await admetos_bus.ensure_subscriptions(org, cfg=cfg, send=bus.send, origin=ORIGIN)
    assert result.ok, result.reason
    [sid] = [s["id"] for s in bus.subs.values()
             if s["filter"] == admetos_bus.ACCOUNTS_MEMBER_FILTER
             and s["endpoint"] == f"{ORIGIN}{URL}" and s["id"] in result.created]
    return f"whsec_{sid}"


def _event(org: str, subject: str, *, kind: str = "removed", event_id: str | None = None,
           at: datetime | None = None, **data) -> dict:
    body = {"org": org, "memberId": f"mem_{subject}", "userId": subject, "role": "member",
            "by": "usr_owner"}
    if kind == "removed":
        body["reason"] = "removed"
    else:
        body["previousRole"] = "member"
    body.update(data)
    return {
        "specversion": "1.0", "id": event_id or f"evt_{uuid4().hex[:10]}",
        "source": "adm://accounts", "type": f"com.admetos.accounts.member.{kind}",
        "time": (at or datetime.now(UTC)).isoformat(), "orgid": org,
        "subject": f"urn:admetos:accounts:person:{subject}",
        "actortype": "system", "actorid": "accounts", "datacontenttype": "application/json",
        "data": body,
    }


async def _post(client: httpx.AsyncClient, env: dict, secret: str):
    body = json.dumps(env).encode()
    return await client.post(URL, content=body, headers={
        "admetos-signature": admetos_bus.sign_webhook(secret, body),
        "content-type": "application/json",
    })


async def _sign_in(client, issuer: FakeIssuer, subject: str, email: str, org: str) -> str:
    org_claim = {"id": org, "slug": "acme", "name": "Acme", "role": "admin"}
    res = await client.post(
        "/api/v1/auth/admetos/session",
        json={"id_token": issuer.id_token(sub=subject, email=email, org=org_claim),
              "access_token": issuer.access_token(sub=subject, org=org_claim, iat=int(time.time()) - 5),
              "nonce": NONCE},
        headers={"authorization": basic_auth()},
    )
    assert res.status_code == 200, res.text
    return res.json()["session_token"]


def _person_token(issuer: FakeIssuer, subject: str, org: str, iat: int) -> str:
    return issuer.access_token(
        sub=subject, iat=iat, exp=iat + 300, scope="openid context:read context:write",
        org={"id": org, "slug": "acme", "name": "Acme", "role": "admin"})


async def test_member_events_end_to_end(pool, monkeypatch):
    from backend.main import create_app
    from backend.rate_limit import limiter

    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    cfg = _cfg()
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: cfg)
    admetos_bus.reset_token_cache()
    limiter._storage.reset()
    from backend.routes import admetos as admetos_routes

    async def _no_subscribe(org_id):  # sign-in's background subscribe: this test drives the bus itself
        return None
    monkeypatch.setattr(admetos_routes, "_subscribe_org", _no_subscribe)
    bus = FakeBus()
    org, other = f"morg_{uuid4().hex[:8]}", f"morg_{uuid4().hex[:8]}"
    secret = await _subscribe(org, bus, cfg)
    other_secret = await _subscribe(other, bus, cfg)
    ada, bob = f"usr_{uuid4().hex[:6]}", f"usr_{uuid4().hex[:6]}"

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ada_session = await _sign_in(client, issuer, ada, f"{ada}@members-it.test", org)
        bob_session = await _sign_in(client, issuer, bob, f"{bob}@members-it.test", other)
        ada_token = _person_token(issuer, ada, org, int(time.time()) - 5)

        def h(tok):
            return {"authorization": f"Bearer {tok}"}

        assert (await client.get("/api/v1/users/me", headers=h(ada_session))).status_code == 200
        assert (await client.get("/api/v1/users/me", headers=h(ada_token))).status_code == 200

        # A wrong signature is refused, and changes nothing.
        removed_id = f"evt_removed_{uuid4().hex[:8]}"
        removed = _event(org, ada, event_id=removed_id)
        assert (await _post(client, removed, "whsec_wrong")).status_code == 401
        # So is another org's subscription secret for this org's event.
        assert (await _post(client, removed, other_secret)).status_code == 401
        # And a Scalar subscription's secret: it carries deals, not members.
        scalar_sid = await pool.fetchval(
            "select subscription_id from admetos_subscriptions where org_id = $1 and filter = $2",
            org, "com.admetos.scalar.deal.won")
        assert (await _post(client, removed, f"whsec_{scalar_sid}")).status_code == 401
        assert (await client.get("/api/v1/users/me", headers=h(ada_session))).status_code == 200

        # A signed removal ends Ada's access through the org.
        res = await _post(client, removed, secret)
        assert res.status_code == 202 and res.json() == {"accepted": True, "duplicate": False}
        assert (await client.get("/api/v1/users/me", headers=h(ada_session))).status_code == 401
        assert (await client.get("/api/v1/users/me", headers=h(ada_token))).status_code == 401
        row = await pool.fetchrow(
            "select u.admetos_org_id, u.admetos_org_role from users u join admetos_identities i "
            "on i.user_id = u.id where i.subject = $1", ada)
        assert (row["admetos_org_id"], row["admetos_org_role"]) == (None, None)
        [audit] = await pool.fetch(
            "select actor_id, action, metadata from admin_audit_log where action = 'admetos.member.removed' "
            "and metadata->>'event_id' = $1", removed_id)
        meta = json.loads(audit["metadata"])
        assert audit["actor_id"] == "admetos:accounts"
        assert (meta["org"], meta["reason"], meta["sessions_ended"], meta["org_unmapped"]) == (
            org, "removed", 1, True)

        # A token from before the removal cannot open a new session either.
        res = await client.post(
            "/api/v1/auth/admetos/session",
            json={"id_token": issuer.id_token(sub=ada, email=f"{ada}@members-it.test",
                                              org={"id": org, "slug": "acme", "name": "Acme", "role": "admin"}),
                  "access_token": issuer.access_token(
                      sub=ada, iat=int(time.time()) - 60,
                      org={"id": org, "slug": "acme", "name": "Acme", "role": "admin"}),
                  "nonce": NONCE},
            headers={"authorization": basic_auth()},
        )
        assert res.status_code == 403 and res.json()["detail"] == "sign_in_refused"
        # One issued after it (Admetos let Ada back in) works.
        later = _person_token(issuer, ada, org, int(time.time()) + 2)
        assert (await client.get("/api/v1/users/me", headers=h(later))).status_code == 200

        # The replay is a no-op: acknowledged, nothing applied twice.
        res = await _post(client, removed, secret)
        assert res.status_code == 202 and res.json() == {"accepted": True, "duplicate": True}
        assert await pool.fetchval(
            "select count(*) from admin_audit_log where metadata->>'event_id' = $1", removed_id) == 1

        # Another org's removal of Bob touches nothing in this org, and
        # an event naming an org it was not delivered for is ignored.
        mismatch = _event(org, bob)
        mismatch["data"]["org"] = other
        res = await _post(client, mismatch, secret)
        assert res.status_code == 202 and res.json()["accepted"] is False
        assert (await client.get("/api/v1/users/me", headers=h(bob_session))).status_code == 200
        res = await _post(client, _event(other, ada), other_secret)
        assert res.status_code == 202 and res.json()["accepted"] is True
        assert (await client.get("/api/v1/users/me", headers=h(bob_session))).status_code == 200

        # role_changed sets the mirrored role on an account still mapped to
        # the org, and never maps one that is not.
        res = await _post(client, _event(other, bob, kind="role_changed", role="admin"), other_secret)
        assert res.status_code == 202 and res.json()["duplicate"] is False
        assert await pool.fetchval(
            "select u.admetos_org_role from users u join admetos_identities i on i.user_id = u.id "
            "where i.subject = $1", bob) == "admin"
        res = await _post(client, _event(other, ada, kind="role_changed", role="owner"), other_secret)
        assert res.status_code == 202
        assert await pool.fetchval(
            "select u.admetos_org_id from users u join admetos_identities i on i.user_id = u.id "
            "where i.subject = $1", ada) is None
        # Role never becomes platform admin.
        assert await pool.fetchval(
            "select u.role from users u join admetos_identities i on i.user_id = u.id "
            "where i.subject = $1", bob) == "user"

        # Malformed but signed is 422; off is 404.
        bad = _event(other, bob)
        bad["data"]["role"] = "superuser"
        assert (await _post(client, bad, other_secret)).status_code == 422
        monkeypatch.setattr(admetos_bus, "bus_config", lambda: None)
        assert (await _post(client, _event(org, ada), secret)).status_code == 404
