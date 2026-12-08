"""Admetos research (ADR 0033) from Marketer, offline: the machine token at the
research audience, the calls the MCP tools reach, and trend research
preferring research over Exa with Exa as the fallback. No network, no DB."""
from __future__ import annotations

import json

import httpx
import pytest

from marketer import admetos_bus, admetos_research
from marketer.articles import exa
from marketer.research import trends

ISSUER = "https://issuer.test"
RESEARCH = "https://research.test"
ORG = "org_acme12345"


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    from marketer.config import settings

    monkeypatch.setattr(settings, "admetos_issuer", ISSUER)
    monkeypatch.setattr(settings, "admetos_client_id", "marketer-web")
    monkeypatch.setattr(settings, "admetos_client_secret", "placeholder-client-secret")
    monkeypatch.setattr(settings, "admetos_research_url", f"{RESEARCH}/")
    admetos_bus.reset_token_cache()
    yield
    admetos_bus.reset_token_cache()


class Fake:
    """A fake issuer and research service. ``answer`` decides research's replies."""

    def __init__(self, answer=None) -> None:
        self.seen: list[tuple[str, str, dict]] = []
        self.minted = 0
        self.answer = answer or (lambda method, url, kw: (200, {"result": {"results": []}, "receipt": {"id": "rsr_x"}}))

    async def send(self, method: str, url: str, **kw):
        self.seen.append((method, url, kw))
        if url == f"{ISSUER}/oauth2/token":
            self.minted += 1
            return httpx.Response(200, json={"access_token": f"tok_{self.minted}", "expires_in": 300},
                                  headers={"content-type": "application/json"})
        status, body = self.answer(method, url, kw)
        return httpx.Response(status, json=body, headers={"content-type": "application/json"})

    def calls(self):
        return [s for s in self.seen if s[1].startswith(RESEARCH)]


def _org(monkeypatch, org: str | None = ORG):
    async def org_for_user(user_id: str):
        return org

    monkeypatch.setattr(admetos_research, "org_for_user", org_for_user)


def test_config_is_off_without_the_url_or_the_client(monkeypatch):
    from marketer.config import settings

    assert admetos_research.research_config().url == RESEARCH
    monkeypatch.setattr(settings, "admetos_research_url", "")
    assert admetos_research.research_config() is None
    monkeypatch.setattr(settings, "admetos_research_url", "http://research.example.com")
    assert admetos_research.research_config() is None
    monkeypatch.setattr(settings, "admetos_research_url", RESEARCH)
    monkeypatch.setattr(settings, "admetos_client_secret", "")
    assert admetos_research.research_config() is None


async def test_the_token_is_for_research_with_the_three_scopes_and_cached(monkeypatch):
    _org(monkeypatch)
    f = Fake()
    await admetos_research.search("u1", "who ranks", ["seo tools"], send=f.send)
    await admetos_research.search("u1", "who ranks", ["seo tools"], send=f.send)
    mints = [s for s in f.seen if s[1].endswith("/oauth2/token")]
    assert len(mints) == 1
    form = mints[0][2]["data"]
    assert form["resource"] == "urn:admetos:research"
    assert form["scope"] == "research:read research:run catalog:call"
    assert form["org"] == ORG
    for _, _, kw in f.calls():
        assert kw["headers"]["authorization"] == "Bearer tok_1"
        assert admetos_bus.trace_id_of(kw["headers"]["traceparent"])


async def test_a_bus_token_for_the_same_org_is_not_reused(monkeypatch):
    _org(monkeypatch)
    cfg = admetos_research.research_config()
    admetos_bus._tokens[f"{ISSUER}|marketer-web|{ORG}|urn:admetos:events|events:subscribe"] = ("bus", 9e12)
    f = Fake()
    await admetos_research.catalog_search("u1", "backlinks", send=f.send)
    assert f.minted == 1
    assert admetos_research.token_key(cfg, ORG) in admetos_bus._tokens


async def test_a_401_mints_once_more_and_no_more(monkeypatch):
    _org(monkeypatch)
    replies = iter([(401, {}), (200, {"ok": True})])
    f = Fake(lambda m, u, kw: next(replies))
    assert await admetos_research.catalog_describe("u1", "seo.backlinks", send=f.send) == {"ok": True}
    assert f.minted == 2

    admetos_bus.reset_token_cache()
    g = Fake(lambda m, u, kw: (401, {}))
    with pytest.raises(admetos_research.ResearchError) as e:
        await admetos_research.catalog_describe("u1", "seo.backlinks", send=g.send)
    assert e.value.status == 401 and g.minted == 2


async def test_the_calls_say_what_research_reads(monkeypatch):
    _org(monkeypatch)
    f = Fake()
    await admetos_research.search("u1", "What do buyers ask?", ["crm pricing"], mode="fast", max_results=5, send=f.send)
    method, url, kw = f.calls()[-1]
    assert (method, url) == ("POST", f"{RESEARCH}/v1/search")
    assert kw["json"] == {"objective": "What do buyers ask?", "queries": ["crm pricing"], "mode": "fast", "maxResults": 5}

    await admetos_research.catalog_search("u1", "keyword volume", 3, send=f.send)
    assert f.calls()[-1][1] == f"{RESEARCH}/v1/catalog/search?q=keyword+volume&limit=3"

    await admetos_research.catalog_call("u1", "seo.backlinks", {"domain": "acme.example"}, send=f.send)
    assert f.calls()[-1][2]["json"] == {"tool": "seo.backlinks", "arguments": {"domain": "acme.example"}}

    await admetos_research.catalog_call("u1", "seo.backlinks", max_cost_micros=10_000_000, send=f.send)
    assert f.calls()[-1][2]["json"]["maxCostMicros"] == 250_000


async def test_an_id_that_is_not_a_catalog_tool_never_leaves(monkeypatch):
    _org(monkeypatch)
    f = Fake()
    for bad in ("../admin", "seo/backlinks", "Seo.Backlinks", ""):
        with pytest.raises(admetos_research.ResearchError) as e:
            await admetos_research.catalog_describe("u1", bad, send=f.send)
        assert e.value.status == 400
    assert f.seen == []


async def test_refusals_an_operator_can_act_on(monkeypatch):
    f = Fake()
    _org(monkeypatch, None)
    with pytest.raises(admetos_research.ResearchError) as e:
        await admetos_research.search("u1", "x", ["x"], send=f.send)
    assert e.value.status == 409
    _org(monkeypatch)
    broke = Fake(lambda m, u, kw: (402, {"error": "insufficient_funds"}))
    with pytest.raises(admetos_research.ResearchError) as e:
        await admetos_research.search("u1", "x", ["x"], send=broke.send)
    assert e.value.status == 402 and "Admetos wallet" in e.value.message

    admetos_bus.reset_token_cache()

    async def refusing(method, url, **kw):
        return httpx.Response(400, json={"error": "invalid_grant"}, headers={"content-type": "application/json"})

    with pytest.raises(admetos_research.ResearchError) as e:
        await admetos_research.search("u1", "x", ["x"], send=refusing)
    assert e.value.code == "not_installed"


async def test_serp_pages_come_back_in_the_shape_exa_returns():
    hits = [{"url": "https://www.acme.example/guide", "title": "Guide", "excerpts": ["one", "two"]},
            {"title": "no url"}]
    f = Fake(lambda m, u, kw: (200, {"result": {"results": hits}, "receipt": {"id": "rsr_x"}}))
    pages = await admetos_research.serp_pages(ORG, "crm pricing", 4, send=f.send)
    assert pages == [{"title": "Guide", "url": "https://www.acme.example/guide", "domain": "acme.example",
                      "wordCountEstimate": None, "highlights": ["one", "two"], "excerpt": "one\ntwo"}]
    assert f.calls()[-1][2]["json"]["maxResults"] == 4


# ------------------------------------------------- trends prefer research


def _niche():
    from tests.test_trend_research import make_niche  # noqa: PLC0415

    return make_niche()


async def test_trend_sources_come_from_research_when_the_account_has_an_org(monkeypatch):
    asked: list[str] = []

    async def research_pages(org_id, keyword, num_results=8, send=None):
        asked.append(org_id)
        return [{"title": keyword, "url": f"https://r.example/{len(asked)}", "domain": "r.example"}]

    async def no_exa(keyword, num_results=8):
        raise AssertionError("exa should not be asked")

    monkeypatch.setattr(admetos_research, "serp_pages", research_pages)
    monkeypatch.setattr(exa, "serp_pages", no_exa)
    pages, queries = await trends.gather_sources(_niche(), ORG)
    assert asked == [ORG] * len(queries)
    assert len(pages) == len(queries)


async def test_trend_sources_fall_back_to_exa_when_research_refuses_or_there_is_no_org(monkeypatch):
    async def refuse(org_id, keyword, num_results=8, send=None):
        raise admetos_research.ResearchError(402, "insufficient_funds", "no funds")

    exa_asked: list[str] = []

    async def exa_pages(keyword, num_results=8):
        exa_asked.append(keyword)
        return [{"title": keyword, "url": f"https://e.example/{len(exa_asked)}", "domain": "e.example"}]

    monkeypatch.setattr(admetos_research, "serp_pages", refuse)
    monkeypatch.setattr(exa, "serp_pages", exa_pages)
    pages, queries = await trends.gather_sources(_niche(), ORG)
    assert exa_asked == queries and len(pages) == len(queries)

    exa_asked.clear()
    await trends.gather_sources(_niche(), None)
    assert exa_asked == queries


def test_the_mcp_tools_are_declared_and_registered():
    from marketer import mcp_policy

    assert mcp_policy.policy("research_web").effect == "external"
    assert mcp_policy.policy("catalog_call").effect == "external"
    assert mcp_policy.policy("catalog_search").effect == "read"
    assert mcp_policy.policy("catalog_describe").effect == "read"
    manifest = json.loads(open("web/public/.well-known/admetos-app.json").read())
    for scope in ("research:read", "research:run", "catalog:call"):
        assert scope in manifest["auth"]["scopes"]
    # Agents reach research through Marketer's tools, never with the research scopes themselves.
    assert set(manifest["auth"]["agents"]["scopes"]) == {"context:read", "context:write"}
