"""The campaign object's plan and the Studio port, offline.

Money is integer minor units; no key means not configured and nothing is
generated; events carry no prompt or copy; declared tools match the tools
the server registers (the conformance kit's policy.declarations-match-tools
and policy.tools-declared rules, ported)."""
from __future__ import annotations

import base64
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from marketer import admetos_bus, admetos_outbox, campaign_audience, campaign_plan, mcp_policy, mcp_server
from marketer.mcp_tools.studio import local_id
from marketer.studio import adapters as studio_adapters
from marketer.studio import variants
from marketer.studio.port import CostMeter, GenerationRequest, NotConfigured

from .studio_fake import FakeAdapter

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "web" / "public" / ".well-known" / "admetos-app.json"

# ---------------------------------------------------------------- money


def test_money_is_integer_minor_units():
    assert campaign_plan.to_minor(Decimal("12.34")) == 1234
    assert campaign_plan.to_minor(Decimal("0.005")) == 1  # half up at the cent
    assert campaign_plan.to_minor(Decimal("0.0049")) == 0
    assert campaign_plan.from_minor(1234) == Decimal("12.34")
    assert campaign_plan.money(Decimal("100.00")).model_dump() == {"amount_minor": 10000, "currency": "USD"}


def test_money_refuses_floats():
    with pytest.raises(TypeError):
        campaign_plan.to_minor(12.34)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        campaign_plan.from_minor(12.5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        campaign_plan.Money(amount_minor=12.5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        campaign_plan.CampaignGoal(metric="clicks", target=10.5)  # type: ignore[arg-type]


def test_campaign_create_takes_the_budget_once_and_never_as_a_float(monkeypatch):
    from backend.routes.campaigns import CampaignCreate

    assert CampaignCreate(name="x", budget_minor=5000).budget_minor == 5000
    assert CampaignCreate(name="x", budget_usd=Decimal("50.00")).budget_usd == Decimal("50.00")
    for bad in ({"budget_minor": 50.5}, {"budget_minor": 5000, "budget_usd": "50"}, {},
                {"budget_usd": "50.001"}, {"budget_minor": 100, "currency": "EUR"}):
        with pytest.raises(ValidationError):
            CampaignCreate(name="x", **bad)


# ------------------------------------------------------------------ plan


def test_goal_and_audience_shapes():
    g = campaign_plan.CampaignGoal(metric="signups", target=500, by="2027-03-01")
    assert g.model_dump(mode="json") == {"metric": "signups", "target": 500, "by": "2027-03-01"}
    with pytest.raises(ValidationError):
        campaign_plan.CampaignGoal(metric="vibes", target=1)
    with pytest.raises(ValidationError):
        campaign_plan.CampaignGoal(metric="clicks", target=0)

    a = campaign_plan.AudienceQuery.model_validate({"search": {"q": "founders", "is": "person"}})
    assert a.stored() == {"search": {"q": "founders", "is": "person", "limit": 20}}
    n = campaign_plan.AudienceQuery.model_validate(
        {"neighbours": {"urn": "urn:admetos:scalar:company:acme", "depth": 2}})
    assert n.stored() == {"neighbours": {"urn": "urn:admetos:scalar:company:acme", "depth": 2, "limit": 50}}
    for bad in ({}, {"search": {}}, {"search": {"q": "x"}, "neighbours": {"urn": "urn:admetos:a:b:c"}},
                {"neighbours": {"urn": "Ada Lovelace"}}, {"search": {"q": "x", "limit": 500}},
                {"search": {"is": "celebrity"}}, {"names": ["Ada"]}):
        with pytest.raises(ValidationError):
            campaign_plan.AudienceQuery.model_validate(bad)


def test_channels_are_normalized_and_bounded():
    assert campaign_plan.normalize_channels(["TikTok", "tiktok", " reels "]) == ["tiktok", "reels"]
    with pytest.raises(ValueError):
        campaign_plan.normalize_channels(["not a channel"])
    with pytest.raises(ValueError):
        campaign_plan.normalize_channels([f"c{i}x" for i in range(13)])


# -------------------------------------------------------------- audience


def _cfg() -> admetos_bus.BusConfig:
    return admetos_bus.BusConfig(issuer="https://accounts.test", client_id="marketer-web",
                                 client_secret="s", events_url="https://events.test", secret_key=b"")


async def test_audience_is_not_run_without_the_graph(monkeypatch):
    monkeypatch.setattr(campaign_audience, "config", lambda: None)
    with pytest.raises(campaign_audience.AudienceUnavailable):
        await campaign_audience.run({"search": {"q": "x"}}, org_id="org_1")
    with pytest.raises(campaign_audience.AudienceUnavailable):
        await campaign_audience.run({"search": {"q": "x"}}, org_id=None, cfg=_cfg())


async def test_audience_runs_the_stored_query_on_the_graph():
    admetos_bus.reset_token_cache()
    seen: list[httpx.Request] = []

    async def send(method: str, url: str, **kw):
        req = httpx.Request(method, url, params=kw.get("params"), headers=kw.get("headers"),
                            content=kw.get("content"), data=kw.get("data"))
        seen.append(req)
        if "/token" in url or url.endswith("/oauth/token"):
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 300})
        if req.url.path == "/v1/graph/search":
            return httpx.Response(200, json={"nodes": [{"urn": "urn:admetos:scalar:contact:1"}]})
        return httpx.Response(500, json={"secret": "never shown"})

    answer = await campaign_audience.run(
        {"search": {"q": "founders", "is": "person", "limit": 5}}, org_id="org_1", cfg=_cfg(), send=send)
    assert answer == {"nodes": [{"urn": "urn:admetos:scalar:contact:1"}]}
    graph = [r for r in seen if r.url.path.startswith("/v1/graph")]
    assert len(graph) == 1
    assert dict(graph[0].url.params) == {"q": "founders", "is": "person", "limit": "5"}
    assert graph[0].headers["authorization"] == "Bearer tok"

    with pytest.raises(campaign_audience.AudienceError) as e:
        await campaign_audience.run({"neighbours": {"urn": "urn:admetos:scalar:company:1"}},
                                    org_id="org_1", cfg=_cfg(), send=send)
    assert "500" in str(e.value) and "never shown" not in str(e.value)


# ----------------------------------------------------------------- studio


def test_no_key_means_not_configured(monkeypatch):
    from marketer.config import settings

    for key in ("openai_api_key", "xai_api_key", "elevenlabs_api_key"):
        monkeypatch.setattr(settings, key, "")
    for kind in ("image", "video", "voice", "copy"):
        with pytest.raises(NotConfigured):
            studio_adapters.adapter_for(kind)  # type: ignore[arg-type]
    assert all(not row["configured"] for row in studio_adapters.catalog())
    # A named provider that is not configured is refused even when another is.
    monkeypatch.setattr(settings, "openai_api_key", "set-in-env")
    assert studio_adapters.adapter_for("voice").provider == "openai"
    with pytest.raises(NotConfigured):
        studio_adapters.adapter_for("voice", "elevenlabs")
    # The catalog says whether a key exists, never the key.
    assert "set-in-env" not in json.dumps(studio_adapters.catalog())


def _client(monkeypatch) -> TestClient:
    from marketer.config import settings

    monkeypatch.setattr(settings, "clerk_jwks_url", "")
    monkeypatch.setattr(settings, "database_url", "postgres://stub/stub")
    from backend.auth import AuthCtx, require_user
    from backend.main import create_app

    async def _user():
        return AuthCtx(user_id="user_studio", email="s@example.com")

    app = create_app()
    app.dependency_overrides[require_user] = _user
    return TestClient(app, raise_server_exceptions=False)


def test_generate_with_no_key_writes_nothing_and_says_so(monkeypatch):
    from backend import hosted_safety
    from backend.routes import studio as route
    from marketer.config import settings
    from marketer.repos import studio_assets

    for key in ("openai_api_key", "xai_api_key", "elevenlabs_api_key"):
        monkeypatch.setattr(settings, key, "")

    async def allowed(_key):
        return None

    async def never(**_kw):
        raise AssertionError("nothing is written when no provider is configured")

    monkeypatch.setattr(route, "refuse_if_flag_off", allowed)
    monkeypatch.setattr(route, "refuse_unbilled_generate", lambda: None)
    monkeypatch.setattr(studio_assets, "start", never)
    monkeypatch.setattr(route, "_dispatch", lambda *_a: (_ for _ in ()).throw(AssertionError("no run")))
    assert hosted_safety  # imported for the patch target's module
    r = _client(monkeypatch).post("/api/v1/studio/assets", json={"kind": "image", "prompt": "a cat"})
    assert r.status_code == 503
    assert r.json()["detail"] == "no image provider is configured"


async def test_cost_is_measured_from_the_provider_and_forwarded(monkeypatch, tmp_path):
    """The image adapter wraps openai_images unchanged; its own pricing is the cost."""
    from marketer.services import openai_images
    from marketer.services.openai_pricing import image_cost

    png = base64.b64encode(b"\x89PNG fake").decode()

    async def fake_call(prompt, **_kw):
        return type("R", (), {"data": [type("D", (), {"b64_json": png})()]})()

    monkeypatch.setattr(openai_images, "_call_api", fake_call)
    monkeypatch.setattr("marketer.billing.gates.raise_if_unbilled", lambda: None)
    logged: list[dict] = []

    class Inner:
        async def ensure_can_spend(self, _est):
            return None

        async def log(self, **kw):
            logged.append(kw)

    meter = CostMeter(inner=Inner())
    made = await studio_adapters.OpenAIImage().generate(
        GenerationRequest(kind="image", prompt="a cat", out_dir=tmp_path), meter)
    assert made.cost_usd == image_cost("medium") and made.path and made.path.is_file()
    assert [e["cost_usd"] for e in logged] == [image_cost("medium")]
    assert isinstance(campaign_plan.to_minor(made.cost_usd), int)


async def test_video_needs_a_still(tmp_path):
    from marketer.studio.port import GenerationRefused

    with pytest.raises(GenerationRefused):
        await studio_adapters.GrokVideo().generate(
            GenerationRequest(kind="video", prompt="pan", out_dir=tmp_path), CostMeter())


def test_fake_adapter_is_test_only():
    assert not any(type(a).__name__ == "FakeAdapter" for a in studio_adapters.ADAPTERS)
    assert studio_adapters.adapter_for("copy", adapters=(FakeAdapter(configured=False), FakeAdapter())) \
        .configured()


# --------------------------------------------------------------- variants


def R(i: str, e: int | None, r: int | None) -> variants.Reading:
    return variants.Reading(i, e, r)


def test_variants_need_the_minimum_sample():
    small = [R("a", 999, 500), R("b", 999, 1)]
    assert variants.grade(small) == {"a": "undecided", "b": "undecided"}
    one = [R("a", 5000, 500), R("b", None, None)]
    assert variants.grade(one) == {"a": "undecided", "b": "undecided"}


def test_a_clear_winner_and_losers():
    out = variants.grade([R("a", 5000, 500), R("b", 5000, 300), R("c", 5000, 250)])
    assert out == {"a": "winning", "b": "losing", "c": "losing"}


def test_too_close_to_call_stays_undecided():
    out = variants.grade([R("a", 1000, 102), R("b", 1000, 100), R("c", 1000, 20)])
    assert out == {"a": "undecided", "b": "undecided", "c": "losing"}


def test_unreadable_numbers_never_grade():
    out = variants.grade([R("a", 5000, 6000), R("b", 5000, 100), R("c", 5000, -1)])
    assert out == {"a": "undecided", "b": "undecided", "c": "undecided"}


def test_reading_from_post_metrics():
    assert variants.reading_from_post_metrics("a", None) == R("a", None, None)
    row = {"impressions": None, "views": 2000, "likes": 10, "comments": None, "shares": 5, "saves": 1}
    assert variants.reading_from_post_metrics("a", row) == R("a", 2000, 16)
    row = {"impressions": 3000, "views": 9000, "likes": None, "comments": None, "shares": None, "saves": None}
    assert variants.reading_from_post_metrics("a", row) == R("a", 3000, None)


# ----------------------------------------------------------------- events


def test_studio_asset_card_carries_no_prompt_or_copy():
    data = admetos_outbox.studio_asset_data("copy", uuid4(), "Spring launch", uuid4())
    assert data["object"] == {"is": "file", "title": "Copy", "mediaType": "text/plain"}
    assert {link["rel"] for link in data["links"]} == {"part_of", "from"}
    assert set(data) == {"object", "links"}


def test_manifest_declares_the_asset_object():
    objects = {o["kind"]: o for o in json.loads(MANIFEST.read_text())["objects"]}
    assert objects["asset"]["url"] == "https://www.marketer.sh/campaigns/assets/{id}"
    assert objects["campaign"]["is"] == "work"
    page = ROOT / "web" / "app" / "(app)" / "campaigns" / "assets" / "[id]" / "page.tsx"
    assert page.is_file()
    assert "events:read" in json.loads(MANIFEST.read_text())["auth"]["scopes"]


# ------------------------------------------------------------------ tools


def test_local_id_takes_an_id_or_its_urn():
    assert local_id("abc", "asset") == "abc"
    assert local_id("urn:admetos:marketer:asset:abc", "asset") == "abc"
    for bad in ("urn:admetos:marketer:campaign:abc", "urn:admetos:scalar:asset:abc",
                "urn:admetos:marketer:asset:"):
        with pytest.raises(ValueError):
            local_id(bad, "asset")


STUDIO_TOOLS = {"update_campaign", "campaign_audience", "studio_providers", "studio_generate",
                "list_studio_assets", "get_studio_asset", "grade_variants", "link_asset_post"}


async def test_declared_tools_match_registered_tools():
    """policy.tools-declared and policy.declarations-match-tools from the
    Admetos conformance kit (packages/conformance/src/policy.ts), against
    tools/list from the real server."""
    server = mcp_server.build_server(base_url="http://x", token="mkt_x")
    listed = {t.name: t for t in await server.list_tools()}
    declared = {d["name"]: d for d in json.loads(MANIFEST.read_text())["mcp"]["tools"]}
    assert set(listed) == set(declared)
    assert STUDIO_TOOLS <= set(listed)
    problems: list[str] = []
    for name, d in declared.items():
        props = listed[name].inputSchema.get("properties", {})
        if "target" in d and d["target"]["argument"] not in props:
            problems.append(f"{name}.target")
        for field in ("compensation", "observe"):
            t = d.get(field)
            if not isinstance(t, dict):
                continue
            other = listed.get(t["tool"])
            if other is None:
                problems.append(f"{name}.{field}: {t['tool']} not listed")
                continue
            for param, pointer in t["arguments"].items():
                if param not in other.inputSchema.get("properties", {}):
                    problems.append(f"{name}.{field}: {param} not an argument of {t['tool']}")
                if pointer.startswith("/arguments/") and pointer.split("/")[2] not in props:
                    problems.append(f"{name}.{field}: {pointer} not an argument of {name}")
        if "observe" in d and declared[d["observe"]["tool"]]["effect"] != "read":
            problems.append(f"{name}.observe is not a read")
        if d["effect"] in ("destructive", "external") and d.get("irreversible") is False:
            problems.append(f"{name}: irreversible false")
    assert problems == []
    gen = declared["studio_generate"]
    assert gen["effect"] == "external" and gen["compensation"] == "none"
    assert gen["observe"] == {"tool": "get_studio_asset", "arguments": {"asset_id": "/result/id"}}
    assert declared["update_campaign"]["target"] == {"argument": "campaign_id"}
    for name in STUDIO_TOOLS:
        assert mcp_policy.TOOL_POLICY[name].declaration(name) == declared[name]


async def test_studio_generate_result_is_structured_for_the_gateway():
    """observe reads /result/id, so the tool answers an object, not text."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/api/v1/studio/assets"
        assert json.loads(request.content) == {"kind": "copy", "prompt": "hi",
                                               "campaign_id": "c1"}
        return httpx.Response(202, json={"id": "a1", "status": "generating"})

    server = mcp_server.build_server(client_factory=lambda: mcp_server.MarketerClient(
        base_url="http://x", token="mkt_x", transport=httpx.MockTransport(handler)))
    _content, structured = await server.call_tool(
        "studio_generate", {"kind": "copy", "prompt": "hi",
                            "campaign_id": "urn:admetos:marketer:campaign:c1"})
    assert structured == {"id": "a1", "status": "generating"}
