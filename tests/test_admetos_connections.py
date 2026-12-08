"""Admetos connections (ADR 0035) from Marketer, offline: ads connect in
Accounts, status comes from /v1/toolkits, tools are built from the schemas
/v1/tools publishes, and runs go through /v1/execute for the person. The
service here is a fake that keeps the product API's shapes and its one usage
rule; there is no provider, no network and no database."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest

from marketer import admetos_bus, admetos_connections as ac
from marketer.repos.ads import AdAccount
from marketer.services import ad_connections, composio_client

ISSUER = "https://issuer.test"
CONNECTIONS = "https://connections.test"
ORG = "org_acme12345"
PERSON = "usr_ada0000001"
ACCOUNT = ac.Account(org_id=ORG, org_slug="acme", person_id=PERSON)

CATALOG = {
    "googleads": [{
        "slug": "googleads_get_campaign_by_name", "name": "Get campaign", "description": "Read a campaign.",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    }],
    "metaads": [{"slug": "metaads_get_insights", "name": "Insights", "description": "Read ad insights.",
                 "inputSchema": None}],
}


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    from marketer.config import settings

    monkeypatch.setattr(settings, "admetos_issuer", ISSUER)
    monkeypatch.setattr(settings, "admetos_client_id", "marketer-web")
    monkeypatch.setattr(settings, "admetos_client_secret", "placeholder-client-secret")
    monkeypatch.setattr(settings, "admetos_connections_url", f"{CONNECTIONS}/")
    monkeypatch.setattr(settings, "app_url", "https://marketer.test")
    monkeypatch.setattr(settings, "ads_enabled", True)
    monkeypatch.setattr(settings, "composio_api_key", "")
    admetos_bus.reset_token_cache()
    yield
    admetos_bus.reset_token_cache()


class Fake:
    """A fake issuer and connections service. ``connected`` holds the toolkits
    with a connection granted to Marketer for PERSON; ``expired`` makes the
    next call answer 401 once."""

    def __init__(self, connected=("googleads",)) -> None:
        self.connected = set(connected)
        self.seen: list[tuple[str, str, dict]] = []
        self.minted = 0
        self.expired = False

    async def send(self, method: str, url: str, **kw):
        self.seen.append((method, url, kw))
        if url == f"{ISSUER}/oauth2/token":
            self.minted += 1
            return _json(200, {"access_token": f"tok_{self.minted}", "expires_in": 300})
        assert kw["headers"]["authorization"].startswith("Bearer tok_")
        if self.expired:
            self.expired = False
            return _json(401, {"error": "invalid_token"})
        parts = urlsplit(url)
        q = parse_qs(parts.query)
        if method == "GET" and parts.path == "/v1/toolkits":
            mine = q.get("actor") == [f"person:{PERSON}"]
            return _json(200, {"toolkits": [
                {"slug": s, "name": s, "kind": "connect", "usable": mine and s in self.connected}
                for s in ("googleads", "metaads")
            ] + [{"slug": "exa", "name": "Exa", "kind": "instant", "usable": True}]})
        if method == "GET" and parts.path == "/v1/tools":
            wanted = q["toolkits"][0].split(",")
            return _json(200, {"tools": [t for k in wanted for t in CATALOG.get(k, [])]})
        if method == "POST" and parts.path == "/v1/execute":
            body = kw["json"]
            toolkit = body["tool"].split("_", 1)[0]
            if toolkit not in CATALOG:
                return _json(200, {"ok": False, "error": {"code": "unknown_tool", "message": "No such tool."}, "receipt": "rcp_1"})
            if toolkit not in self.connected or body.get("actor") != {"kind": "person", "id": PERSON}:
                return _json(200, {"ok": False, "error": {"code": "not_connected", "message": "Connect it in Admetos."}, "receipt": "rcp_2"})
            return _json(200, {"ok": True, "data": {"echo": body["arguments"]}, "receipt": "rcp_3", "source": "connection"})
        return _json(404, {"error": "not_found"})

    def calls(self):
        return [s for s in self.seen if s[1].startswith(CONNECTIONS)]


def _json(status: int, body: dict) -> httpx.Response:
    return httpx.Response(status, json=body, headers={"content-type": "application/json"})


def _linked(monkeypatch, account: ac.Account | None = ACCOUNT, fake: Fake | None = None):
    async def account_for_user(user_id: str):
        return account

    monkeypatch.setattr(ac, "account_for_user", account_for_user)
    if fake is not None:
        monkeypatch.setattr(ac, "_send", fake.send)


# ------------------------------------------------------------------ config


def test_config_is_off_without_the_url_or_the_client(monkeypatch):
    from marketer.config import settings

    assert ac.connections_config().url == CONNECTIONS
    monkeypatch.setattr(settings, "admetos_connections_url", "http://connections.example.com")
    assert ac.connections_config() is None
    monkeypatch.setattr(settings, "admetos_connections_url", CONNECTIONS)
    monkeypatch.setattr(settings, "admetos_client_secret", "")
    assert ac.connections_config() is None


def test_the_connect_url_is_the_orgs_connections_page_in_accounts():
    url = ac.connect_url(ac.connections_config(), ACCOUNT, "meta_ads", ac.default_return_to())
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}" == ISSUER
    assert parts.path == "/orgs/acme/connections"
    assert parse_qs(parts.query) == {"toolkit": ["metaads"], "return_to": ["https://marketer.test/ads"]}
    with pytest.raises(ac.ConnectionsError):
        ac.connect_url(ac.connections_config(), ACCOUNT, "tiktok_ads")


# ------------------------------------------------------------ the product API


async def test_the_token_is_for_connections_with_both_scopes_and_cached(monkeypatch):
    f = Fake()
    _linked(monkeypatch, fake=f)
    await ac.usable("u1", "google_ads")
    await ac.usable("u1", "google_ads")
    mints = [s for s in f.seen if s[1].endswith("/oauth2/token")]
    assert len(mints) == 1
    data = mints[0][2]["data"]
    assert data["resource"] == "urn:admetos:connections"
    assert data["scope"] == "connections:read connections:use"
    assert data["org"] == ORG


async def test_status_is_read_from_toolkits_for_the_person(monkeypatch):
    f = Fake(connected=("googleads",))
    _linked(monkeypatch, fake=f)
    assert await ac.usable("u1", "google_ads") is True
    assert await ac.usable("u1", "meta_ads") is False
    assert parse_qs(urlsplit(f.calls()[0][1]).query) == {"actor": [f"person:{PERSON}"]}


async def test_a_401_drops_the_token_and_tries_once_more(monkeypatch):
    f = Fake()
    _linked(monkeypatch, fake=f)
    await ac.usable("u1", "google_ads")
    f.expired = True
    assert await ac.usable("u1", "google_ads") is True
    assert f.minted == 2


async def test_unlinked_or_unconfigured_accounts_are_refused_plainly(monkeypatch):
    from marketer.config import settings

    _linked(monkeypatch, account=None, fake=Fake())
    with pytest.raises(ac.ConnectionsError) as e:
        await ac.usable("u1", "google_ads")
    assert e.value.status == 409 and e.value.code == "no_org"
    monkeypatch.setattr(settings, "admetos_connections_url", "")
    with pytest.raises(ac.ConnectionsError) as e:
        await ac.usable("u1", "google_ads")
    assert e.value.status == 501


async def test_execute_names_the_person_and_returns_the_receipt(monkeypatch):
    f = Fake()
    _linked(monkeypatch, fake=f)
    out = await ac.execute("u1", "googleads_get_campaign_by_name", {"name": "Spring"})
    assert out == {"successful": True, "data": {"echo": {"name": "Spring"}}, "error": None,
                   "error_code": None, "receipt": "rcp_3"}
    method, url, kw = f.calls()[-1]
    assert (method, urlsplit(url).path) == ("POST", "/v1/execute")
    assert kw["json"]["actor"] == {"kind": "person", "id": PERSON}


async def test_a_refusal_in_the_body_is_a_result_not_an_exception(monkeypatch):
    _linked(monkeypatch, fake=Fake(connected=()))
    out = await ac.execute("u1", "metaads_get_insights", {})
    assert out["successful"] is False
    assert out["error_code"] == "not_connected"
    assert out["receipt"] == "rcp_2"


async def test_agent_tools_are_built_from_the_published_schemas(monkeypatch):
    pytest.importorskip("agents")
    f = Fake()
    _linked(monkeypatch, fake=f)
    tools = await ac.agent_tools("u1", "google_ads")
    assert [t.name for t in tools] == ["googleads_get_campaign_by_name"]
    assert tools[0].params_json_schema == CATALOG["googleads"][0]["inputSchema"]
    assert tools[0].description == "Read a campaign."
    out = json.loads(await tools[0].on_invoke_tool(None, json.dumps({"name": "Spring"})))
    assert out["successful"] is True and out["receipt"] == "rcp_3"


def test_a_tool_without_a_schema_gets_an_empty_object_schema():
    spec = ac.function_spec(CATALOG["metaads"][0])
    assert spec == {"name": "metaads_get_insights", "description": "Read ad insights.",
                    "parameters": {"type": "object", "properties": {}}}


# ------------------------------------------------------------- ad accounts


class Store:
    """In-memory ad_accounts, enough for ad_connections."""

    def __init__(self) -> None:
        self.rows: dict = {}

    async def create_account(self, *, user_id, platform, composio_connection_id="", status="pending", **_):
        now = datetime.now(UTC)
        row = AdAccount(id=uuid4(), user_id=user_id, platform=platform,
                        composio_connection_id=composio_connection_id, status=status,
                        created_at=now, updated_at=now)
        self.rows[row.id] = row
        return row

    async def get_account(self, account_id, *, user_id):
        row = self.rows.get(account_id)
        return row if row and row.user_id == user_id else None

    async def set_account_status(self, account_id, *, user_id, status):
        row = self.rows[account_id]
        row = row.model_copy(update={"status": status})
        self.rows[account_id] = row
        return row


@pytest.fixture
def store(monkeypatch):
    s = Store()
    for name in ("create_account", "get_account", "set_account_status"):
        monkeypatch.setattr(ad_connections.ads_repo, name, getattr(s, name))
    return s


def _no_composio(monkeypatch):
    def boom(**_):
        raise AssertionError("Composio must not be called for an Admetos connection")

    for name in ("initiate_connection", "connection_status", "disconnect", "get_agent_tools", "execute_tool"):
        monkeypatch.setattr(composio_client, name, boom)


async def test_connecting_chooses_admetos_and_stores_no_provider_id(monkeypatch, store):
    _no_composio(monkeypatch)
    _linked(monkeypatch, fake=Fake())
    out = await ad_connections.start_connection(user_id="u1", platform="google_ads")
    assert out["provider"] == "admetos"
    assert out["redirect_url"].startswith(f"{ISSUER}/orgs/acme/connections?toolkit=googleads")
    row = next(iter(store.rows.values()))
    assert row.composio_connection_id == "admetos:googleads" and row.status == "pending"


async def test_an_unlinked_account_keeps_the_composio_flow(monkeypatch, store):
    _linked(monkeypatch, account=None, fake=Fake())
    monkeypatch.setattr(composio_client, "initiate_connection",
                        lambda **_: composio_client.ConnectionInit("ca_1", "https://composio.test/x"))
    out = await ad_connections.start_connection(user_id="u1", platform="google_ads")
    assert out["redirect_url"] == "https://composio.test/x"
    assert next(iter(store.rows.values())).composio_connection_id == "ca_1"


async def test_status_follows_admetos_and_a_lost_connection_is_an_error(monkeypatch, store):
    _no_composio(monkeypatch)
    f = Fake(connected=())
    _linked(monkeypatch, fake=f)
    out = await ad_connections.start_connection(user_id="u1", platform="google_ads")
    aid = UUID(out["account_id"])
    assert (await ad_connections.refresh_status(user_id="u1", account_id=aid)).status == "pending"
    f.connected.add("googleads")
    assert (await ad_connections.refresh_status(user_id="u1", account_id=aid)).status == "active"
    f.connected.clear()
    assert (await ad_connections.refresh_status(user_id="u1", account_id=aid)).status == "error"


async def test_status_is_left_alone_when_admetos_cannot_say(monkeypatch, store):
    _no_composio(monkeypatch)
    f = Fake()
    _linked(monkeypatch, fake=f)
    out = await ad_connections.start_connection(user_id="u1", platform="google_ads")

    async def down(method, url, **kw):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(ac, "_send", down)
    row = await ad_connections.refresh_status(user_id="u1", account_id=UUID(out["account_id"]))
    assert row.status == "pending"


async def test_disconnect_stops_using_it_without_touching_the_connection(monkeypatch, store):
    _no_composio(monkeypatch)
    f = Fake()
    _linked(monkeypatch, fake=f)
    out = await ad_connections.start_connection(user_id="u1", platform="google_ads")
    row = await ad_connections.disconnect(user_id="u1", account_id=UUID(out["account_id"]))
    assert row.status == "disconnected"
    assert not f.calls()


async def test_tools_and_runs_for_an_admetos_account_go_through_admetos(monkeypatch, store):
    pytest.importorskip("agents")
    _no_composio(monkeypatch)
    f = Fake()
    _linked(monkeypatch, fake=f)
    out = await ad_connections.start_connection(user_id="u1", platform="google_ads")
    aid = UUID(out["account_id"])
    assert await ad_connections.agent_tools(user_id="u1", account_id=aid) == []  # not active yet
    await ad_connections.refresh_status(user_id="u1", account_id=aid)
    tools = await ad_connections.agent_tools(user_id="u1", account_id=aid)
    assert [t.name for t in tools] == ["googleads_get_campaign_by_name"]
    res = await ad_connections.execute_tool(user_id="u1", account_id=aid,
                                            slug="googleads_get_campaign_by_name", arguments={"name": "x"})
    assert res["successful"] is True and res["receipt"] == "rcp_3"


def test_the_manifest_asks_for_the_connections_scopes():
    manifest = json.loads(open("web/public/.well-known/admetos-app.json").read())
    assert {"connections:read", "connections:use"} <= set(manifest["auth"]["scopes"])
    assert not {"connections:read", "connections:use"} & set(manifest["auth"]["agents"]["scopes"])
