"""Admetos Accounts member and person events, offline: the parser trusts nothing
before the signature matches, validates the envelope against the Accounts
contract (ACCOUNTS_EVENT_DATA), and the route is absent while the bus is
off. Behaviour against real rows: tests/integration/test_pg_admetos_members.py."""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from marketer import admetos_bus, admetos_members

SECRET = "whsec_members"


def _env(kind: str = "removed", **changes) -> dict:
    data = {"org": "org_1", "memberId": "mem_1", "userId": "usr_ada", "role": "admin", "by": "usr_owner"}
    if kind == "removed":
        data["reason"] = "left"
    else:
        data["previousRole"] = "member"
    env = {
        "specversion": "1.0", "id": "evt_1", "source": "adm://accounts",
        "type": f"com.admetos.accounts.member.{kind}", "time": "2026-12-07T10:00:00Z",
        "orgid": "org_1", "subject": "urn:admetos:accounts:person:usr_ada", "data": data,
    }
    for key, value in changes.items():
        if key.startswith("data_"):
            data[key[5:]] = value
        else:
            env[key] = value
    return env


def _parse(env: dict, secret: str = SECRET):
    body = json.dumps(env).encode()
    return admetos_members.parse(body, admetos_bus.sign_webhook(secret, body), [SECRET])


def test_a_removal_parses():
    e = _parse(_env())
    assert (e.type, e.org_id, e.subject, e.role, e.reason, e.previous_role) == (
        admetos_members.REMOVED, "org_1", "usr_ada", "admin", "left", None)
    assert e.time.isoformat() == "2026-12-07T10:00:00+00:00"
    assert e.detail() == {"org": "org_1", "member_id": "mem_1", "role": "admin",
                          "by": "usr_owner", "reason": "left"}


def test_a_role_change_parses():
    e = _parse(_env("role_changed"))
    assert (e.type, e.role, e.previous_role, e.reason) == (
        admetos_members.ROLE_CHANGED, "admin", "member", None)


def _erased(**changes) -> dict:
    env = _env(type="com.admetos.accounts.person.erased", id="evt_erased")
    env["data"] = {k: v for k, v in env["data"].items() if k in ("org", "userId", "by")}
    return {**env, **changes}


def test_an_erasure_parses():
    e = _parse(_erased())
    assert (e.type, e.org_id, e.subject, e.member_id, e.role, e.reason) == (
        admetos_members.ERASED, "org_1", "usr_ada", None, None, None)
    assert e.detail() == {"org": "org_1", "by": "usr_owner"}


@pytest.mark.parametrize("drop", ["org", "userId", "by"])
def test_an_erasure_needs_its_ids(drop):
    env = _erased()
    del env["data"][drop]
    with pytest.raises(admetos_members.EventRefused) as e:
        _parse(env)
    assert e.value.status == 422


def test_an_erasure_that_disagrees_with_its_envelope_is_ignored():
    with pytest.raises(admetos_members.Ignored):
        _parse(_erased(subject="urn:admetos:accounts:person:usr_bob"))
    with pytest.raises(admetos_members.Ignored):
        _parse(_erased(type="com.admetos.accounts.person.renamed"))


def test_signature_is_checked_first():
    body = json.dumps(_env()).encode()
    for header in (None, "t=1,v1=00", admetos_bus.sign_webhook("whsec_other", body),
                   admetos_bus.sign_webhook(SECRET, body, now=1)):
        with pytest.raises(admetos_members.EventRefused) as e:
            admetos_members.parse(body, header, [SECRET])
        assert e.value.status == 401
    with pytest.raises(admetos_members.EventRefused) as e:
        admetos_members.parse(body, admetos_bus.sign_webhook(SECRET, body), [])
    assert e.value.status == 401


@pytest.mark.parametrize("changes", [
    {"specversion": "0.3"},
    {"source": "adm://scalar"},
    {"id": ""},
    {"orgid": None},
    {"subject": "urn:admetos:scalar:contact:c1"},
    {"time": "yesterday"},
    {"data_role": "superuser"},
    {"data_reason": "fired"},
    {"data_userId": ""},
    {"data_by": None},
])
def test_malformed_is_422(changes):
    with pytest.raises(admetos_members.EventRefused) as e:
        _parse(_env(**changes))
    assert e.value.status == 422


def test_role_change_needs_a_previous_role():
    with pytest.raises(admetos_members.EventRefused) as e:
        _parse(_env("role_changed", data_previousRole="root"))
    assert e.value.status == 422


@pytest.mark.parametrize("changes", [
    {"type": "com.admetos.accounts.member.invited"},
    {"data_org": "org_2"},
    {"subject": "urn:admetos:accounts:person:usr_bob"},
])
def test_verified_but_not_ours_is_ignored(changes):
    with pytest.raises(admetos_members.Ignored):
        _parse(_env(**changes))


def test_route_is_absent_while_the_bus_is_off(monkeypatch):
    from marketer.config import settings
    monkeypatch.setattr(settings, "database_url", "postgres://stub/stub")
    monkeypatch.setattr(admetos_bus, "bus_config", lambda: None)
    from backend.main import create_app

    client = TestClient(create_app(), raise_server_exceptions=False)
    assert client.post("/api/v1/admetos/events", content=b"{}").status_code == 404


# --------------------------------------------------------- trace context

INBOUND = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


async def test_calls_back_to_admetos_continue_the_inbound_trace(monkeypatch):
    import contextvars

    import httpx

    seen: list[str] = []

    async def send(method, url, **kw):
        seen.append(kw["headers"]["traceparent"])
        return httpx.Response(200, json={"access_token": "tok", "expires_in": 300},
                              headers={"content-type": "application/json"})

    cfg = admetos_bus.BusConfig(issuer="https://issuer.test", client_id="c", client_secret="s",
                                events_url="https://events.test", secret_key=b"k" * 32)
    monkeypatch.setattr(admetos_bus, "_otel_trace_id", lambda: None)
    admetos_bus.reset_token_cache()

    async def handle() -> str:
        trace_id = admetos_bus.continue_trace(INBOUND)
        await admetos_bus.machine_token(cfg, "org_1", "events:subscribe", send)
        return trace_id

    # Run as a request would: in a context of its own.
    trace_id = await contextvars.copy_context().run(lambda: asyncio.ensure_future(handle()))
    assert trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert len(seen) == 1
    assert admetos_bus.trace_id_of(seen[0]) == trace_id
    assert seen[0].split("-")[2] != "00f067aa0ba902b7"
    # Nothing leaks past that request.
    assert admetos_bus.current_trace_id() is None


def test_a_missing_or_malformed_traceparent_starts_a_trace(monkeypatch):
    import contextvars

    monkeypatch.setattr(admetos_bus, "_otel_trace_id", lambda: None)
    for bad in (None, "garbage", "00-00000000000000000000000000000000-00f067aa0ba902b7-01"):
        trace_id = contextvars.copy_context().run(admetos_bus.continue_trace, bad)
        assert len(trace_id) == 32 and trace_id != "4bf92f3577b34da6a3ce929d0e0e4736"
