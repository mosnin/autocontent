"""The hosted MCP endpoint (/api/mcp) and the tool policy table.

Offline: Admetos tokens come from the fake ES256 issuer, the repos are
stubbed, and every tool call goes through the real app in-process."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from marketer import admetos, admetos_bus, api_coverage, mcp_policy, mcp_server

from .admetos_fake_issuer import ORG, SUBJECT, FakeIssuer, enable

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "web" / "public" / ".well-known" / "admetos-app.json"
USER = SimpleNamespace(id="user_1", email="ada@example.com", role="admin", suspended_at=None)
PAT = "mkt_" + "a" * 40
AGENT_ORG = {"id": "org_1", "slug": "acme", "name": "Acme", "role": "agent"}


def _manifest_tools() -> list[dict]:
    return json.loads(MANIFEST.read_text())["mcp"]["tools"]


# ------------------------------------------------------------ declarations


def test_every_registered_tool_is_declared_in_the_manifest():
    registered = set(api_coverage.enumerate_mcp_tools())
    declared = {t["name"] for t in _manifest_tools()}
    assert registered - declared == set(), "registered tools without a manifest declaration"
    assert declared - registered == set(), "manifest declares tools the server does not have"
    assert set(mcp_policy.TOOL_POLICY) == registered


def test_manifest_tools_are_the_policy_table():
    assert _manifest_tools() == mcp_policy.manifest_tools()
    assert json.loads(MANIFEST.read_text())["mcp"]["url"] == "https://www.marketer.sh/api/mcp"


def test_an_undeclared_tool_cannot_be_registered():
    server = mcp_server.MarketerMCP("t")

    async def not_in_the_table() -> str:
        return ""

    with pytest.raises(mcp_policy.UndeclaredTool):
        server.tool()(not_in_the_table)


def test_tools_that_spend_or_publish_are_external():
    spend = {"enqueue_job", "retry_job", "generate_article", "retry_article", "repurpose_article",
             "submit_video_generation", "retry_video_generation", "replay_failure",
             "start_campaign", "approve_job", "x402_buy_credits", "change_ad_budget",
             "change_ad_status", "decide_ad_approval"}
    for name in spend:
        assert mcp_policy.TOOL_POLICY[name].effect == "external", name
    for name in ("x402_buy_credits", "change_ad_budget", "change_ad_status", "decide_ad_approval"):
        assert mcp_policy.TOOL_POLICY[name].areas == ("billing",), name
    effects = {p.effect for p in mcp_policy.TOOL_POLICY.values()}
    assert effects <= set(mcp_policy.EFFECTS)


async def test_each_tool_carries_its_scope_and_hints():
    server = mcp_server.build_server(base_url="http://x", token="mkt_x")
    for tool in await server.list_tools():
        rule = mcp_policy.TOOL_POLICY[tool.name]
        assert tool.meta == {mcp_policy.META_SCOPES: rule.scopes}, tool.name
        assert tool.annotations.readOnlyHint is (rule.effect == "read"), tool.name


def _dummy_args(schema: dict) -> dict:
    args = {}
    for prop in schema.get("required", []):
        spec = schema["properties"][prop]
        kind = spec.get("type") or next(
            (o.get("type") for o in spec.get("anyOf", []) if o.get("type") != "null"), "string")
        args[prop] = 1 if kind in ("integer", "number") else (
            [] if kind == "array" else {} if kind == "object" else "00000000-0000-0000-0000-000000000001")
    return args


async def test_read_tools_only_read():
    """A read tool only GETs: the API would refuse anything else to a
    context:read token, and the gateway lets read tools through unasked."""
    seen: dict[str, list[str]] = {}
    current = {"name": ""}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.setdefault(current["name"], []).append(request.method)
        return httpx.Response(500, json={"detail": "stub"})

    server = mcp_server.build_server(client_factory=lambda: mcp_server.MarketerClient(
        base_url="http://x", token="mkt_x", transport=httpx.MockTransport(handler)))
    reads = [t for t in await server.list_tools() if mcp_policy.TOOL_POLICY[t.name].effect == "read"]
    assert len(reads) > 30
    for tool in reads:
        current["name"] = tool.name
        try:
            await server.call_tool(tool.name, _dummy_args(tool.inputSchema))
        except Exception:  # noqa: BLE001, S110 - the stub answers 500; only the method matters
            pass
        assert set(seen.get(tool.name, [])) <= {"GET"}, (tool.name, seen[tool.name])
    # Every read tool but the local rate card reaches the API.
    assert {t.name for t in reads} - set(seen) == {"list_image_models"}


# --------------------------------------------------------------- endpoint


@pytest.fixture
def issuer(monkeypatch):
    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    from backend.auth import admetos_repo, tokens_repo, users_repo

    async def user_for_subject(_issuer, subject, org_id):
        return "user_1" if (subject, org_id) == (SUBJECT, ORG["id"]) else None

    async def membership_ended(*_a):
        return False

    async def org_end(_org_id):
        return None

    async def agent_blocked(*_a):
        return False

    async def person_in_org(user_id, org_id, _subject):
        return (user_id, org_id) == ("user_1", ORG["id"])

    async def users_for_org(org_id):
        return ["user_1"] if org_id == ORG["id"] else []

    async def get_user(user_id):
        return USER if user_id == "user_1" else None

    async def get_by_token(token):
        return SimpleNamespace(user_id="user_1") if token == PAT else None

    monkeypatch.setattr(admetos_repo, "user_for_subject", user_for_subject)
    monkeypatch.setattr(admetos_repo, "membership_ended", membership_ended)
    monkeypatch.setattr(admetos_repo, "org_end", org_end)
    monkeypatch.setattr(admetos_repo, "agent_blocked", agent_blocked)
    monkeypatch.setattr(admetos_repo, "person_in_org", person_in_org)
    monkeypatch.setattr(admetos_repo, "users_for_org", users_for_org)
    monkeypatch.setattr(users_repo, "get", get_user)
    monkeypatch.setattr(tokens_repo, "get_by_token", get_by_token)
    return issuer


@pytest.fixture
def client(monkeypatch):
    from backend.main import create_app
    from backend.rate_limit import limiter

    limiter.reset()
    monkeypatch.setattr("backend.main._run_boot_preflight", lambda: None)
    with TestClient(create_app()) as c:
        yield c
    limiter.reset()


def _person(issuer: FakeIssuer, scope: str = "context:read", **overrides) -> str:
    now = int(time.time())
    claims = {"exp": now + 300, "iat": now, "scope": scope, "app": "mcp", "sid": None}
    claims.update(overrides)
    return issuer.access_token(**{k: v for k, v in claims.items() if v is not None})


def _agent(issuer: FakeIssuer, scope: str = "context:read", **overrides) -> str:
    now = int(time.time())
    claims = {"aud": admetos.APP_AUDIENCE, "sub": "agent:agt_scout", "exp": now + 300, "iat": now,
              "org": AGENT_ORG, "agent": {"id": "agt_scout", "name": "scout"},
              "client_id": "mcp-gateway", "app": "mcp", "scope": scope}
    claims.update(overrides)
    token = issuer.sign({"iss": issuer.issuer, **claims}, typ="at+jwt")
    return token


def _rpc(client: TestClient, token: str | None, method: str, params: dict | None = None,
         headers: dict | None = None):
    h = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    if token:
        h["authorization"] = f"Bearer {token}"
    h.update(headers or {})
    return client.post("/api/mcp", headers=h,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def _call(client, token, name, arguments=None):
    res = _rpc(client, token, "tools/call", {"name": name, "arguments": arguments or {}})
    assert res.status_code == 200, res.text
    return res.json()["result"]


def test_missing_bearer_is_refused(client, issuer):
    res = _rpc(client, None, "tools/list")
    assert res.status_code == 401
    assert res.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize("make,status", [
    (lambda i: _person(i, aud="urn:admetos:app:scalar"), 401),  # wrong audience
    (lambda i: _person(i, exp=int(time.time()) - 120, iat=int(time.time()) - 400), 401),  # expired
    (lambda i: _person(i, sub="usr_stranger"), 401),  # never signed in to Marketer
    (lambda i: _person(i, org={**ORG, "id": "org_other"}), 401),  # no account in that org
    (lambda i: _person(i, scope="openid"), 403),  # no context scope at all
    (lambda i: _agent(i, org={**AGENT_ORG, "id": "org_unmapped"}), 403),  # org maps to no account
    (lambda i: "mks_websession", 401),  # a web session is not an MCP credential
    (lambda i: "not-a-token", 401),
])
def test_auth_refusals(client, issuer, make, status):
    res = _rpc(client, make(issuer), "tools/list")
    assert res.status_code == status, res.text


def test_admetos_tokens_refused_while_admetos_is_off(client, issuer, monkeypatch):
    from marketer.config import settings

    token = _person(issuer)
    monkeypatch.setattr(settings, "admetos_issuer", "")
    assert _rpc(client, token, "tools/list").status_code == 401


def test_get_is_not_served(client, issuer):
    assert client.get("/api/mcp", headers={"authorization": f"Bearer {PAT}"}).status_code == 405


def test_tools_list_carries_scopes(client, issuer):
    res = _rpc(client, _agent(issuer), "tools/list")
    assert res.status_code == 200, res.text
    tools = {t["name"]: t for t in res.json()["result"]["tools"]}
    assert set(tools) == set(mcp_policy.TOOL_POLICY)
    assert tools["list_niches"]["_meta"][mcp_policy.META_SCOPES] == ["context:read"]
    assert tools["enqueue_job"]["_meta"][mcp_policy.META_SCOPES] == ["context:write"]


@pytest.mark.parametrize("who", ["agent", "person", "pat"])
def test_a_read_tool_runs_through_the_api(client, issuer, who):
    token = {"agent": _agent(issuer), "person": _person(issuer), "pat": PAT}[who]
    result = _call(client, token, "x402_config")
    assert result["isError"] is False, result
    assert "enabled" in json.loads(result["content"][0]["text"])


@pytest.mark.parametrize("who", ["agent", "person"])
def test_read_only_tokens_cannot_write(client, issuer, monkeypatch, who):
    from marketer.services import ad_connections

    calls = []

    async def start_connection(**kw):
        calls.append(kw)
        return {"redirect_url": "https://example.test/oauth", "account_id": "a"}

    monkeypatch.setattr(ad_connections, "start_connection", start_connection)
    token = _agent(issuer) if who == "agent" else _person(issuer)
    result = _call(client, token, "connect_ad_account", {"platform": "google_ads"})
    assert result["isError"] is True
    assert "context:write" in result["content"][0]["text"]
    assert calls == []


@pytest.mark.parametrize("who", ["agent", "person", "pat"])
def test_write_scope_lets_a_write_through(client, issuer, monkeypatch, who):
    from marketer.services import ad_connections

    calls = []

    async def start_connection(**kw):
        calls.append(kw)
        return {"redirect_url": "https://example.test/oauth", "account_id": "a"}

    monkeypatch.setattr(ad_connections, "start_connection", start_connection)
    token = {"agent": _agent(issuer, scope="context:read context:write"),
             "person": _person(issuer, scope="context:read context:write"), "pat": PAT}[who]
    result = _call(client, token, "connect_ad_account", {"platform": "google_ads"})
    assert result["isError"] is False, result
    assert calls == [{"user_id": "user_1", "platform": "google_ads"}]


def test_an_agent_with_write_still_cannot_decide_a_spend_approval(client, issuer):
    """The API's own rules apply on every call: a person decides spend."""
    token = _agent(issuer, scope="context:read context:write")
    result = _call(client, token, "decide_ad_approval",
                   {"approval_id": "00000000-0000-0000-0000-000000000001", "decision": "approved"})
    assert result["isError"] is True
    assert "403" in result["content"][0]["text"]


def test_tool_calls_continue_the_callers_trace():
    import contextvars

    # A real request has its own context. Keep its inbound trace local so
    # independently ordered test runs never inherit this example span.
    contextvars.copy_context().run(_check_caller_trace)


def _check_caller_trace():
    from backend import mcp_endpoint
    from backend.auth import AuthCtx, McpCaller

    trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    admetos_bus.continue_trace(f"00-{trace}-00f067aa0ba902b7-01")
    caller = McpCaller(ctx=AuthCtx(user_id="u", email="e"), token=PAT,
                       scopes=mcp_policy.ALL_SCOPES, kind="pat")
    token = mcp_endpoint._current.set(mcp_endpoint._Call(caller=caller, ip="203.0.113.9"))
    try:
        hosted = mcp_endpoint.HostedMCP.__new__(mcp_endpoint.HostedMCP)
        hosted._app = None
        c = hosted._client()
        assert admetos_bus.trace_id_of(c._client.headers["traceparent"]) == trace
        assert c._client.headers["authorization"] == f"Bearer {PAT}"
    finally:
        mcp_endpoint._current.reset(token)


def test_campaign_request_id_flows_through_sdk_api_and_read_scope(client, issuer, monkeypatch):
    from decimal import Decimal
    from uuid import UUID, uuid4

    from marketer.models import Campaign
    from marketer.repos import campaigns

    key = uuid4()
    draft = Campaign(id=uuid4(), user_id="user_1", name="Study", objective="Review",
                     budget_usd=Decimal("12.50"))
    creations = []

    async def create(**fields):
        assert fields["user_id"] == "user_1" and fields["request_id"] == key
        if fields["budget_usd"] != draft.budget_usd:
            raise campaigns.CampaignRequestConflict()
        creations.append(fields)
        return draft

    async def lookup(user_id, *, request_id: UUID):
        assert user_id == "user_1" and request_id == key
        return [draft]

    monkeypatch.setattr(campaigns, "create", create)
    monkeypatch.setattr(campaigns, "list_for_user", lookup)
    granted = _agent(issuer, scope="context:read context:write")
    args = {"request_id": str(key), "name": "Study", "objective": "Review", "budget_usd": "12.50"}
    assert _call(client, _agent(issuer), "create_campaign", args)["isError"]
    result = _call(client, granted, "create_campaign", args)
    assert not result["isError"], result
    assert json.loads(result["content"][0]["text"])["status"] == "draft"
    conflict = _call(client, granted, "create_campaign", args | {"budget_usd": "22.50"})
    assert conflict["isError"] and "409" in conflict["content"][0]["text"]
    lookup_result = _call(client, _agent(issuer), "list_campaigns", {"request_id": str(key)})
    assert not lookup_result["isError"], lookup_result
    assert json.loads(lookup_result["content"][0]["text"])[0]["id"] == str(draft.id)
    assert len(creations) == 1
