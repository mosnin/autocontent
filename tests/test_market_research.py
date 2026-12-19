from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from marketer.research import market
from marketer.revenue.sources import SourceRefused


def query(**extra):
    return market.Lookup(
        **{"request_id": uuid4(), "domain": "WWW.Example.com", "max_cost_micros": 10000, **extra}
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"domain": "me@example.com"},
        {"domain": "https://example.com/foo"},
        {"domain": "127.0.0.1"},
        {"max_cost_micros": 10001},
        {"max_cost_micros": 0},
    ],
)
def test_routing_is_bounded(extra):
    with pytest.raises(ValidationError):
        query(**extra)


async def test_user_funded_receipt_no_raw_content(monkeypatch):
    requests = []

    async def post(self, url, **kw):
        assert url == "https://treg.to/call/treg.companies.enrich"
        assert kw["json"] == {"domain": "example.com"}
        requests.append(kw["headers"])
        return httpx.Response(
            200,
            headers={
                "X-Treg-Call-Id": "call_22",
                "X-Treg-Cost-Micro": "0",
                "X-Treg-Original-Cost-Micro": "1250",
            },
            json={
                "data": {
                    "domain": "example.com",
                    "industry": "Software",
                    "email": "p@example.com",
                    "name": "example-token",
                    "headcount": 240,
                }
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    req = query()
    for u in ["alice", "alice", "bob"]:
        assert await market.fetch_company(u, req, "example-token") == (
            "call_22",
            1250,
            {"industry": "Software", "size": "240"},
        )
    assert requests[0] == requests[1] and requests[2] != requests[0]
    assert requests[0]["X-Treg-Token"] == "example-token"
    assert requests[0]["X-Treg-Route-Max-Cost"] == "0.010000"
    assert market.profile_from({"domain": "wrong.com", "name": "wrong"}, "example.com") == {}


@pytest.mark.parametrize(
    "status,headers",
    [
        (402, {}),
        (302, {}),
        (200, {"X-Treg-Error": "1"}),
        (200, {}),
        (200, {"X-Treg-Call-Id": "id", "X-Treg-Cost-Micro": "10500"}),
    ],
)
async def test_refusals_are_sanitized(monkeypatch, status, headers):
    async def post(self, url, **kw):
        return httpx.Response(status, headers=headers, text="sensitive")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(SourceRefused) as refused:
        await market.fetch_company("alice", query(), "fake-token")
    assert "sensitive" not in refused.value.reason


def test_objections_are_independent_and_holds_suppress_copy():
    now = datetime.now(UTC)
    row = dict(
        domain="example.com",
        source=market.SOURCE,
        profile={"size": "55"},
        observed_at=now,
        call_id="call",
        cost_micros=None,
    )
    prior = dict(profile={"size": "42"}, observed_at=now - timedelta(days=1))
    report = dict(
        recurring=[dict(objection="price", buyers=3)],
        claim_reviews=[],
        start="a",
        end_exclusive="b",
        qualified=2,
    )
    obs = market.analysis(row, prior, report, now)
    assert obs["changes"] == {"size": {"previous": "42", "current": "55"}}
    assert "price" in obs["proposed_test"] and obs["cost_micros"] is None
    report["claim_reviews"] = [{"id": "hold"}]
    assert market.analysis(row, prior, report, now)["proposed_test"] is None
    assert market.analysis(row, None, None, now + timedelta(days=31))["state"] == "stale"


def test_agent_cannot_spend_and_token_is_not_echoed(monkeypatch):
    from backend.auth import AuthCtx, require_user
    from backend.main import create_app
    from backend.rate_limit import limiter
    from marketer.config import settings

    monkeypatch.setattr(settings, "database_url", "postgres://stub/stub")
    limiter._storage.reset()
    app = create_app()
    app.dependency_overrides[require_user] = lambda: AuthCtx(
        user_id="u", email="", agent_id="agt_demo"
    )
    client = TestClient(app)
    response = client.post(
        "/api/v1/research/market",
        json=query().model_dump(mode="json"),
        headers={"X-Treg-Token": "private-example"},
    )
    assert response.status_code == 403 and "private-example" not in response.text

    async def lookup(user, body, token):
        assert token == "private-example" and user == "u" and body.domain == "example.com"
        return {"call_id": "receipt"}

    monkeypatch.setattr(market, "lookup", lookup)
    app.dependency_overrides[require_user] = lambda: AuthCtx(user_id="u", email="")
    response = client.post(
        "/api/v1/research/market",
        json=query().model_dump(mode="json"),
        headers={"X-Treg-Token": "private-example"},
    )
    assert response.status_code == 200 and response.json() == {"call_id": "receipt"}
