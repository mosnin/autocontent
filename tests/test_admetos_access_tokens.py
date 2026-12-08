"""Admetos access tokens at Marketer's API: a person's and an agent's
(Admetos docs/specs/tokens.md). Offline, against a fake ES256 issuer."""
from __future__ import annotations

import time

import pytest

from marketer import admetos

from .admetos_fake_issuer import DROP, ORG, SUBJECT, FakeIssuer, config

AGENT_ORG = {"id": "org_1", "slug": "acme", "name": "Acme", "role": "agent"}


def _agent(issuer: FakeIssuer, **overrides):
    now = int(time.time())
    claims = {
        "aud": admetos.APP_AUDIENCE, "sub": "agent:agt_scout", "exp": now + 300, "iat": now,
        "org": AGENT_ORG, "agent": {"id": "agt_scout", "name": "scout"},
        "client_id": "govern-web", "app": "govern", "scope": "context:read context:write",
        "sid": DROP,
    }
    claims.update(overrides)
    return issuer.access_token(**claims)


def _person(issuer: FakeIssuer, **overrides):
    now = int(time.time())
    return issuer.access_token(exp=now + 300, iat=now, scope="openid context:read", **overrides)


async def _verify(issuer: FakeIssuer, token: str):
    return await admetos.verify_access_token(token, cfg=config(), keys=issuer.keyset())


async def test_a_persons_token_is_a_person():
    issuer = FakeIssuer()
    p = await _verify(issuer, _person(issuer))
    assert (p.kind, p.subject, p.org.id, p.org.role) == ("person", SUBJECT, ORG["id"], ORG["role"])
    assert "context:read" in p.scopes and p.agent_id is None


async def test_an_agents_token_is_an_agent():
    issuer = FakeIssuer()
    p = await _verify(issuer, _agent(issuer))
    assert (p.kind, p.agent_id, p.agent_name, p.org.role) == ("agent", "agt_scout", "scout", "agent")
    assert p.scopes == {"context:read", "context:write"}


@pytest.mark.parametrize("change,reason", [
    ({"typ": "JWT"}, "token_typ_mismatch"),
    ({"aud": "urn:admetos:app:scalar"}, "token_audience_mismatch"),
    ({"iss": "https://evil.test"}, "token_issuer_mismatch"),
    ({"exp": int(time.time()) - 120}, "token_expired"),
    ({"exp": int(time.time()) + 900}, "token_lifetime_too_long"),
    ({"org": {**ORG, "role": "app"}}, "org_role_refused"),
    ({"org": [ORG]}, "org_invalid"),
    ({"app": "scalar"}, "app_mismatch"),
    ({"sub": "agent:agt_x"}, "agent_shape"),
])
async def test_person_token_refusals(change, reason):
    issuer = FakeIssuer()
    typ = change.pop("typ", "at+jwt")
    token = issuer.access_token(typ=typ, **{"exp": int(time.time()) + 300, "iat": int(time.time()), **change})
    with pytest.raises(admetos.AdmetosError) as e:
        await _verify(issuer, token)
    assert e.value.reason == reason


@pytest.mark.parametrize("change,reason", [
    ({"aud": [admetos.APP_AUDIENCE, "urn:admetos:app:scalar"]}, "agent_audience"),
    ({"sub": "agent:agt_other"}, "agent_subject_mismatch"),
    ({"agent": {"id": "usr_1", "name": "x"}}, "agent_invalid"),
    ({"agent": DROP}, "agent_missing"),
    ({"scope": "context:read email"}, "agent_person_scope"),
    ({"act": {"sub": "agt_x"}}, "agent_shape"),
    ({"exp": int(time.time()) + 3600}, "token_lifetime_too_long"),
])
async def test_agent_token_refusals(change, reason):
    issuer = FakeIssuer()
    with pytest.raises(admetos.AdmetosError) as e:
        await _verify(issuer, _agent(issuer, **change))
    assert e.value.reason == reason


async def test_a_token_signed_by_another_key_is_refused():
    issuer, other = FakeIssuer(), FakeIssuer()
    token = issuer.sign({"iss": issuer.issuer, "sub": SUBJECT, "aud": admetos.APP_AUDIENCE,
                         "exp": int(time.time()) + 300, "iat": int(time.time()), "org": ORG},
                        typ="at+jwt", key=other.key)
    with pytest.raises(admetos.AdmetosError):
        await _verify(issuer, token)


def test_only_at_jwt_headers_route_to_the_access_token_verifier():
    issuer = FakeIssuer()
    assert admetos.looks_like_access_token(_person(issuer))
    assert not admetos.looks_like_access_token(issuer.id_token())
    assert not admetos.looks_like_access_token("mkt_abc")
    assert not admetos.looks_like_access_token("a.b.c")
