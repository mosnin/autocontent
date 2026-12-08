"""Admetos org and agent lifecycle events, offline: the parser trusts nothing
before the signature matches, takes Accounts' events only from Accounts and
about the envelope's org, Govern's only from Govern, and an uninstall only
when it is Marketer's. Behaviour against real rows:
tests/integration/test_pg_admetos_lifecycle.py."""
from __future__ import annotations

import json

import pytest

from marketer import admetos_bus, admetos_lifecycle, admetos_members

SECRET = "whsec_lifecycle"
AGENT = "agt_builder0001"


def _accounts(kind: str, **changes) -> dict:
    data = {"org": "org_1"}
    if kind == "installation.removed":
        data["appId"] = "marketer"
    if kind == "agent.revoked":
        data["agentId"] = AGENT
    env = {
        "specversion": "1.0", "id": "evt_1", "source": "adm://accounts",
        "type": f"com.admetos.accounts.{kind}", "time": "2026-12-08T10:00:00Z",
        "orgid": "org_1", "data": data,
    }
    return _apply(env, changes)


def _govern(kind: str, **changes) -> dict:
    data: dict = {"agentId": AGENT}
    if kind == "agent.status_changed":
        data["status"] = "suspended"
    env = {
        "specversion": "1.0", "id": "evt_2", "source": "adm://govern",
        "type": f"com.admetos.govern.{kind}", "time": "2026-12-08T10:00:00Z",
        "orgid": "org_1", "subject": f"urn:admetos:govern:agent:{AGENT}", "data": data,
    }
    return _apply(env, changes)


def _apply(env: dict, changes: dict) -> dict:
    for key, value in changes.items():
        if key.startswith("data_"):
            if value is None:
                env["data"].pop(key[5:], None)
            else:
                env["data"][key[5:]] = value
        else:
            env[key] = value
    return env


def _parse(env: dict, secret: str = SECRET):
    body = json.dumps(env).encode()
    return admetos_lifecycle.parse(body, admetos_bus.sign_webhook(secret, body), [SECRET])


def test_an_uninstall_of_marketer_ends_the_org():
    e = _parse(_accounts("installation.removed"))
    assert (e.kind, e.end_reason, e.org_id) == ("org_ended", "installation_removed", "org_1")
    assert e.detail() == {"org": "org_1", "end_reason": "installation_removed"}


def test_an_org_deletion_ends_the_org():
    e = _parse(_accounts("organization.deleted"))
    assert (e.kind, e.end_reason) == ("org_ended", "organization_deleted")


def test_a_revocation_blocks_the_agent():
    e = _parse(_accounts("agent.revoked"))
    assert (e.kind, e.agent_id, e.block) == ("agent_stopped", AGENT, "revoked")


def test_govern_events():
    e = _parse(_govern("agent.status_changed"))
    assert (e.kind, e.agent_id, e.block, e.status) == ("agent_stopped", AGENT, "govern_status", "suspended")
    e = _parse(_govern("agent.status_changed", data_status="active"))
    assert (e.kind, e.block) == ("agent_active", None)
    e = _parse(_govern("agent.deleted"))
    assert (e.kind, e.block) == ("agent_stopped", "govern_deleted")
    # A Govern instance is still Govern; the subject names the agent when data does not.
    e = _parse(_govern("agent.deleted", source="adm://govern/eu", data_agentId=None, subject=AGENT))
    assert e.agent_id == AGENT
    assert e.time.isoformat() == "2026-12-08T10:00:00+00:00"


def test_signature_is_checked_first():
    body = json.dumps(_accounts("organization.deleted")).encode()
    for header in (None, "t=1,v1=00", admetos_bus.sign_webhook("whsec_other", body),
                   admetos_bus.sign_webhook(SECRET, body, now=1)):
        with pytest.raises(admetos_members.EventRefused) as e:
            admetos_lifecycle.parse(body, header, [SECRET])
        assert e.value.status == 401
    with pytest.raises(admetos_members.EventRefused) as e:
        admetos_lifecycle.parse(body, admetos_bus.sign_webhook(SECRET, body), [])
    assert e.value.status == 401


@pytest.mark.parametrize("env", [
    _accounts("installation.removed", data_appId="operate"),
    _accounts("organization.deleted", data_org="org_2"),
    _accounts("organization.deleted", data_org=None),
    _accounts("organization.deleted", source="adm://operate"),
    _accounts("agent.revoked", data_agentId="agt_x"),
    _accounts("agent.revoked", source="adm://govern"),
    _govern("agent.deleted", source="adm://accounts"),
    _govern("agent.deleted", source="adm://governor"),
    _govern("agent.deleted", data_agentId="not-an-agent"),
    _govern("agent.deleted", type="com.admetos.govern.agent.created"),
])
def test_verified_but_not_ours_is_ignored(env):
    with pytest.raises(admetos_members.Ignored):
        _parse(env)


@pytest.mark.parametrize("env", [
    _accounts("organization.deleted", specversion="0.3"),
    _accounts("organization.deleted", id=""),
    _accounts("organization.deleted", time="yesterday"),
    _govern("agent.status_changed", data_status=""),
])
def test_malformed_is_422(env):
    with pytest.raises(admetos_members.EventRefused) as e:
        _parse(env)
    assert e.value.status == 422


def test_each_lifecycle_type_has_its_own_subscription():
    subscribed = dict(admetos_bus.SUBSCRIPTIONS)
    for t in admetos_bus.LIFECYCLE_TYPES:
        assert subscribed[t] == admetos_bus.ACCOUNTS_WEBHOOK_PATH
        # No wildcard Marketer holds covers it.
        assert not t.startswith(admetos_bus.ACCOUNTS_MEMBER_FILTER.removesuffix("*"))
        assert not t.startswith(admetos_bus.ACCOUNTS_PERSON_FILTER.removesuffix("*"))
    assert set(admetos_bus.LIFECYCLE_TYPES) == {
        admetos_lifecycle.INSTALLATION_REMOVED, admetos_lifecycle.ORGANIZATION_DELETED,
        admetos_lifecycle.AGENT_REVOKED, admetos_lifecycle.GOVERN_AGENT_STATUS_CHANGED,
        admetos_lifecycle.GOVERN_AGENT_DELETED,
    }
