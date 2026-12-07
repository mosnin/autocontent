"""HTTP-level tests for /api/v1/revenue without a database: the router is
mounted, user routes need a credential, request bodies are validated before
any repo is touched, and the Scalar webhook refuses unless it is configured
and signed. Behaviour against real rows lives in
tests/integration/test_pg_revenue.py."""
from __future__ import annotations

from fastapi.testclient import TestClient


def _reset_limiter():
    from backend.rate_limit import limiter
    limiter._storage.reset()


def _client(monkeypatch, *, authed: bool = True) -> TestClient:
    from marketer.config import settings
    monkeypatch.setattr(settings, "clerk_jwks_url", "")
    monkeypatch.setattr(settings, "database_url", "postgres://stub/stub")
    from backend.auth import AuthCtx, require_user
    from backend.main import create_app

    async def _fake():
        return AuthCtx(user_id="user_rev", email="r@t.com")

    app = create_app()
    if authed:
        app.dependency_overrides[require_user] = _fake
    return TestClient(app, raise_server_exceptions=False)


def test_user_routes_need_a_credential(monkeypatch):
    _reset_limiter()
    client = _client(monkeypatch, authed=False)
    for path in ("/api/v1/revenue/overview", "/api/v1/revenue/runs", "/api/v1/revenue/audit"):
        assert client.get(path).status_code == 401


def test_bodies_are_validated_before_the_database(monkeypatch):
    _reset_limiter()
    client = _client(monkeypatch)
    h = {"Authorization": "Bearer mkt_x"}
    bad = [
        ("/api/v1/revenue/consents", {"subject": "urn:admetos:scalar:contact:c1",
                                       "purpose": "marketing", "state": "granted",
                                       "policy_version": "v1"}),
        ("/api/v1/revenue/consents", {"subject": "ada@example.com", "purpose": "attribution",
                                       "state": "granted", "policy_version": "v1"}),
        ("/api/v1/revenue/touches", {"subject": "urn:admetos:scalar:contact:c1",
                                      "campaign_urn": "urn:admetos:scalar:deal:d1",
                                      "idempotency_key": "k"}),
        ("/api/v1/revenue/outcomes", {"source_ref": "urn:admetos:scalar:deal:d1", "state": "won",
                                       "value_minor": -5, "idempotency_key": "k"}),
        ("/api/v1/revenue/outcomes", {"source_ref": "not-a-urn", "state": "won",
                                       "value_minor": 5, "idempotency_key": "k"}),
        ("/api/v1/revenue/conversions", {"outcome_id": "00000000-0000-0000-0000-000000000000",
                                          "destination": "tiktok_ads"}),
    ]
    for path, body in bad:
        assert client.post(path, json=body, headers=h).status_code == 422, (path, body)
    resp = client.patch("/api/v1/revenue/policy", json={"window_days": 0}, headers=h)
    assert resp.status_code == 422
    resp = client.get("/api/v1/revenue/proof",
                      params={"campaign_urn": "urn:admetos:scalar:deal:d1"}, headers=h)
    assert resp.status_code == 422


def test_scalar_webhook_fails_closed(monkeypatch):
    _reset_limiter()
    from marketer import admetos_bus
    client = _client(monkeypatch, authed=False)
    url = "/api/v1/revenue/sources/scalar/events"
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: None)
    assert client.post(url, content=b"{}", headers={"admetos-signature": "t=1,v1=00"}).status_code == 503
    cfg = admetos_bus.BusConfig(issuer="https://issuer.test", client_id="c", client_secret="s",
                                events_url="https://events.test", secret_key=b"k" * 32)
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: cfg)

    async def no_secrets(org_id, cfg, filters=None):
        return []
    monkeypatch.setattr(admetos_bus, "held_secrets", no_secrets)
    assert client.post(url, content=b"{}").status_code == 401
    assert client.post(url, content=b"{}", headers={"admetos-signature": "t=1,v1=00"}).status_code == 401
    body = b'{"orgid": "org_1"}'
    sig = admetos_bus.sign_webhook("whsec_other", body)
    assert client.post(url, content=body, headers={"admetos-signature": sig}).status_code == 401
    assert client.post(url, content=b"x" * (128 * 1024 + 1)).status_code == 413
