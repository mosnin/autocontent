"""Offline checks for Marketer deployments using Admetos and the Orbit receiver."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from marketer import admetos
from marketer.config import settings
from scripts import migrate
from scripts.release_migrations import REQUIRED

from .admetos_fake_issuer import FakeIssuer


def identity(monkeypatch, issuer: FakeIssuer) -> None:
    monkeypatch.setattr(settings, "admetos_issuer", issuer.issuer)
    monkeypatch.setattr(settings, "admetos_client_id", "client-marketer-test")
    monkeypatch.setattr(settings, "admetos_client_secret", "fixture-only")
    monkeypatch.setattr(settings, "admetos_required", True)
    monkeypatch.setattr(settings, "clerk_jwks_url", "")
    monkeypatch.setattr(admetos, "_keysets", {issuer.issuer: issuer.keyset()})


def test_required_identity_never_silently_uses_clerk(monkeypatch):
    from backend.main import create_app  # noqa: PLC0415

    identity(monkeypatch, FakeIssuer())
    monkeypatch.setattr(settings, "clerk_jwks_url", "https://clerk.example/keys")
    monkeypatch.setattr(settings, "admetos_client_id", "")
    with pytest.raises(RuntimeError, match="Admetos sign-in"):
        create_app()
    monkeypatch.setattr(settings, "admetos_client_id", "client-marketer-test")
    monkeypatch.setattr(settings, "admetos_issuer", "http://unconfigured.example")
    with pytest.raises(RuntimeError, match="trusted HTTPS"):
        create_app()


@pytest.mark.parametrize("mismatch", [False, True])
def test_active_identity_signing_keys_control_readiness(monkeypatch, mismatch):
    from backend.main import create_app  # noqa: PLC0415
    from backend.routes import healthz  # noqa: PLC0415

    issuer = FakeIssuer(discovery_issuer="https://wrong.example" if mismatch else None)
    identity(monkeypatch, issuer)

    class FakePool:
        async def fetchval(self, query):
            return 1

    async def pool():
        return FakePool()

    monkeypatch.setattr(healthz, "get_pool", pool)
    monkeypatch.setattr(migrate, "status", lambda: {"applied": 55, "pending": 0})
    client = TestClient(create_app(), raise_server_exceptions=False)
    result = client.get("/healthz/deep")
    assert result.status_code == (503 if mismatch else 200)
    assert result.json()["checks"]["admetos_jwks"]["ok"] is (not mismatch)
    assert "clerk_jwks" not in result.json()["checks"]
    assert "fixture-only" not in result.text and issuer.issuer not in result.text
    if not mismatch:
        assert client.get("/healthz/deep").status_code == 200
        assert len(issuer.fetches) == 2


def test_preflight_uses_admetos_for_an_unbilled_release(monkeypatch):
    from marketer.services.preflight import check_clerk_audience, check_hosted_safety  # noqa: PLC0415

    identity(monkeypatch, FakeIssuer())
    monkeypatch.setattr(settings, "billing_enabled", False)
    monkeypatch.setattr(settings, "allow_unbilled_usage", True)
    assert check_hosted_safety().status == "warn"
    assert "Admetos" in check_hosted_safety().message
    assert check_clerk_audience().status == "ok"


def test_sql_bundle_must_be_complete_before_connecting(monkeypatch, tmp_path: Path):
    assert "0056_campaign_requests" in REQUIRED
    assert len(REQUIRED) == 55
    assert REQUIRED.issubset({m.id for m in migrate.bundled_migrations()})
    target = tmp_path / "db" / "migrations"
    source = migrate.MIGRATIONS_DIR
    monkeypatch.setattr(migrate, "MIGRATIONS_DIR", target)
    with pytest.raises(RuntimeError, match="unavailable"):
        migrate.bundled_migrations()
    shutil.copytree(source, target)
    (target / "0018_media_library.sql").unlink()
    (target / "0018_media_library.rollback.sql").unlink()
    with pytest.raises(RuntimeError, match="Incomplete"):
        migrate.bundled_migrations()
    shutil.copytree(source, target, dirs_exist_ok=True)
    (target / "0056_campaign_requests.rollback.sql").unlink()
    with pytest.raises(RuntimeError, match="Incomplete"):
        migrate.bundled_migrations()


def test_plan_declines_untracked_history_catalog_drift_and_missing_grants():
    from dataclasses import replace
    from scripts.orbit_readiness import Snapshot, compare

    files = list(migrate.bundled_migrations())
    current = Snapshot(
        ("db", "public", 42, 17, 55), tuple((m.id, m.hash) for m in files), True, True
    )
    assert compare(current, current, files)["ready"]
    for altered in [
        replace(current, history=current.history + (("unknown", "hash"),)),
        replace(current, history=current.history + current.history[:1]),
        replace(current, history=((files[0].id, "different"),) + current.history[1:]),
        replace(current, receipt=False),
    ]:
        assert not compare(altered, altered, files)["compatible"]
    denied = replace(current, permissions=False)
    assert not compare(current, denied, files)["ready"]
    other = replace(current, target=("other", "public", 42, 17, 55))
    assert not compare(current, other, files)["catalogs_match"]
    assert not compare(current, other, files)["ready"]


def test_readiness_exposes_counts_and_checks_not_connection_details(monkeypatch):
    import json
    from scripts import orbit_readiness

    identity(monkeypatch, FakeIssuer())
    monkeypatch.setattr(settings, "web_origin", "https://marketer.example")
    monkeypatch.setattr(settings, "billing_enabled", False)
    monkeypatch.setattr(settings, "allow_unbilled_usage", False)

    def unavailable(*args):
        raise RuntimeError("private-host.example private-DSN")

    monkeypatch.setattr(orbit_readiness, "database_plan", unavailable)
    status = orbit_readiness.check()
    assert not status["local_checks_passed"]
    assert "private" not in json.dumps(status)
    assert "fixture-only" not in json.dumps(status)
    monkeypatch.setattr(orbit_readiness, "database_plan", lambda *args: {"ready": True})
    assert orbit_readiness.check()["local_checks_passed"]
    monkeypatch.setattr(settings, "allow_unbilled_usage", True)
    assert not orbit_readiness.check()["local_checks_passed"]
    monkeypatch.setattr(settings, "billing_enabled", True)
    assert orbit_readiness.check()["local_checks_passed"]
    monkeypatch.setattr(settings, "admetos_required", False)
    assert not orbit_readiness.check()["local_checks_passed"]
