"""The hosted MCP endpoint against real Postgres: a person's Admetos token
and an agent's reach the account through /api/mcp, a read-only token cannot
write, and a token for another org is refused.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import json
import os
import time
from uuid import uuid4

import httpx
import pytest

from marketer import admetos

from ..admetos_fake_issuer import ISSUER, FakeIssuer, enable

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)


@pytest.fixture
async def pool():
    from marketer import db

    db._pool = None
    p = await db.get_pool()
    yield p
    await p.execute("delete from users where email like '%@mcp-it.test'")


async def test_hosted_mcp_end_to_end(pool, monkeypatch):
    from backend.main import create_app
    from backend.rate_limit import limiter

    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    limiter.reset()
    uid, org = f"u_{uuid4().hex[:8]}", f"org_{uuid4().hex[:8]}"
    await pool.execute("insert into users (id, email, admetos_org_id) values ($1, $2, $3)",
                       uid, f"{uid}@mcp-it.test", org)
    await pool.execute(
        "insert into admetos_identities (issuer, subject, user_id, org_id) values ($1, $2, $3, $4)",
        ISSUER, f"s-{uid}", uid, org)
    await pool.execute(
        "insert into brand_kits (user_id, brand_name) values ($1, 'Acme Coffee') "
        "on conflict (user_id) do update set brand_name = excluded.brand_name", uid)
    now = int(time.time())
    org_claim = {"id": org, "slug": "acme", "name": "Acme", "role": "member"}

    def person(scope="context:read", **kw):
        return issuer.access_token(**{"sub": f"s-{uid}", "scope": scope, "org": org_claim,
                                      "app": "mcp", "exp": now + 300, "iat": now, **kw})

    def agent(scope="context:read"):
        return issuer.sign({"iss": issuer.issuer, "aud": admetos.APP_AUDIENCE,
                            "sub": "agent:agt_scout", "org": {**org_claim, "role": "agent"},
                            "agent": {"id": "agt_scout", "name": "scout"}, "app": "mcp",
                            "scope": scope, "exp": now + 300, "iat": now}, typ="at+jwt")

    app = create_app()
    async with app.state.mcp.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            async def call(token, name, arguments=None):
                res = await client.post("/api/mcp", headers={
                    "authorization": f"Bearer {token}",
                    "accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": name, "arguments": arguments or {}}})
                return res

            for token in (person(), agent()):
                res = await call(token, "get_brand_kit")
                assert res.status_code == 200, res.text
                result = res.json()["result"]
                assert result["isError"] is False, result
                assert json.loads(result["content"][0]["text"])["brand_name"] == "Acme Coffee"

            res = await call(agent(), "set_brand_kit", {"brand_name": "Hijacked"})
            assert res.json()["result"]["isError"] is True
            res = await call(person("context:read context:write"), "set_brand_kit",
                             {"brand_name": "Acme Tea"})
            assert res.json()["result"]["isError"] is False, res.text
            assert await pool.fetchval(
                "select brand_name from brand_kits where user_id = $1", uid) == "Acme Tea"

            # This disposable API has no runner, providers or lanes.
            write = person("context:read context:write")
            created = await call(write, "create_campaign", {
                "name": "Synthetic review", "budget_usd": "8.50", "request_id": str(uuid4()),
            })
            campaign = json.loads(created.json()["result"]["content"][0]["text"])
            ref = {"campaign_id": campaign["id"]}
            snapshot = await call(write, "get_campaign", ref)
            revision = json.loads(snapshot.json()["result"]["content"][0]["text"])["launch_revision"]
            await pool.execute(
                "update campaigns set budget_usd=10 where id=$1::uuid", campaign["id"]
            )
            stale = await call(write, "start_campaign", {**ref, "expected_revision": revision})
            assert stale.json()["result"]["isError"]
            assert await pool.fetchval(
                "select status from campaigns where id=$1::uuid", campaign["id"]
            ) == "draft"
            current = await call(write, "get_campaign", ref)
            new_revision = json.loads(current.json()["result"]["content"][0]["text"])["launch_revision"]
            assert new_revision != revision
            denied = await call(agent(), "start_campaign", {**ref, "expected_revision": new_revision})
            assert denied.json()["result"]["isError"]
            started = await call(write, "start_campaign", {**ref, "expected_revision": new_revision})
            assert not started.json()["result"]["isError"]
            assert await pool.fetchval(
                "select status from campaigns where id=$1::uuid", campaign["id"]
            ) == "running"

            # The person has no account in another org: its token reaches nothing here.
            other = {**org_claim, "id": "org_elsewhere"}
            assert (await call(person(org=other), "get_brand_kit")).status_code == 401
