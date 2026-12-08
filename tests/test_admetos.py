"""Sign in with Admetos: token verification, the on/off gate in require_user,
and the backend routes. Offline: a fake ES256 issuer, repos monkeypatched.
Linking, sessions and replay against real Postgres live in
tests/integration/test_pg_admetos.py."""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from fastapi.testclient import TestClient

from marketer import admetos
from marketer.models import User

from .admetos_fake_issuer import (
    BACKCHANNEL,
    CLIENT_ID,
    DROP,
    NONCE,
    ORG,
    SUBJECT,
    FakeIssuer,
    basic_auth,
    config,
    enable,
)


@pytest.fixture
def issuer() -> FakeIssuer:
    return FakeIssuer()


async def _sign_in(iss: FakeIssuer, *, id_token=None, access_token=None, nonce=NONCE):
    return await admetos.verify_sign_in(
        id_token or iss.id_token(),
        access_token or iss.access_token(),
        nonce=nonce,
        cfg=config(),
        keys=iss.keyset(),
    )


async def _refused(coro) -> str:
    with pytest.raises(admetos.AdmetosError) as ei:
        await coro
    return ei.value.reason


# ------------------------------------------------------------------ config gate


def test_off_unless_all_three_are_set(monkeypatch):
    from marketer.config import settings

    for field in ("admetos_issuer", "admetos_client_id", "admetos_client_secret"):
        monkeypatch.setattr(settings, field, "")
    assert admetos.config() is None
    monkeypatch.setattr(settings, "admetos_issuer", "https://accounts.admetos.test/")
    monkeypatch.setattr(settings, "admetos_client_id", "c")
    assert admetos.config() is None
    monkeypatch.setattr(settings, "admetos_client_secret", "s")
    cfg = admetos.config()
    assert cfg is not None
    assert cfg.issuer == "https://accounts.admetos.test"
    assert cfg.audience == "urn:admetos:app:marketer"


# ------------------------------------------------------------------ sign-in tokens


async def test_valid_sign_in(issuer):
    ident = await _sign_in(issuer)
    assert ident.subject == SUBJECT
    assert ident.email == "ada@example.com"
    assert ident.email_verified is True
    assert ident.sid == "sid_1"
    assert ident.org == admetos.Org(**ORG)


async def test_email_verified_must_be_the_boolean(issuer):
    ident = await _sign_in(issuer, id_token=issuer.id_token(email_verified="true"))
    assert ident.email_verified is False


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"nonce": "x" * 32}, "nonce_mismatch"),
        ({"nonce": DROP}, "nonce_mismatch"),
        ({"aud": "someone-else"}, "token_audience_mismatch"),
        ({"iss": "https://evil.test"}, "token_issuer_mismatch"),
        ({"exp": int(time.time()) - 3600}, "token_expired"),
        ({"exp": DROP}, "token_invalid"),
        ({"aud": [CLIENT_ID, "other"]}, "azp_missing"),
        ({"aud": [CLIENT_ID, "other"], "azp": "other"}, "azp_mismatch"),
        ({"azp": "other"}, "azp_mismatch"),
        ({"email": DROP}, "email_missing"),
    ],
)
async def test_id_token_refusals(issuer, overrides, reason):
    assert await _refused(_sign_in(issuer, id_token=issuer.id_token(**overrides))) == reason


async def test_id_token_azp_ok_with_multiple_audiences(issuer):
    ident = await _sign_in(issuer, id_token=issuer.id_token(aud=[CLIENT_ID, "x"], azp=CLIENT_ID))
    assert ident.subject == SUBJECT


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"typ": "JWT"}, "token_typ_mismatch"),
        ({"aud": "urn:admetos:app:other"}, "token_audience_mismatch"),
        ({"aud": "urn:admetos:events"}, "token_audience_mismatch"),
        ({"sub": "usr_mallory"}, "subject_mismatch"),
        ({"org": DROP}, "org_invalid"),
        ({"org": [ORG]}, "org_invalid"),
        ({"org": {**ORG, "role": "app"}}, "org_role_refused"),
        ({"org": {**ORG, "slug": ""}}, "org_invalid"),
        ({"client_id": "client_other"}, "client_mismatch"),
        ({"app": "operate"}, "app_mismatch"),
        ({"exp": int(time.time()) - 3600}, "token_expired"),
    ],
)
async def test_access_token_refusals(issuer, kwargs, reason):
    token = issuer.access_token(**kwargs)
    assert await _refused(_sign_in(issuer, access_token=token)) == reason


async def test_application_at_jwt_typ_is_accepted(issuer):
    ident = await _sign_in(issuer, access_token=issuer.access_token(typ="application/at+jwt"))
    assert ident.org.slug == "acme"


async def test_id_token_cannot_stand_in_for_the_access_token(issuer):
    reason = await _refused(_sign_in(issuer, access_token=issuer.id_token()))
    assert reason == "token_typ_mismatch"


async def test_only_es256_is_accepted(issuer):
    hs = jwt.encode({"sub": SUBJECT}, "s" * 32, algorithm="HS256", headers={"kid": issuer.kid})
    assert await _refused(_sign_in(issuer, id_token=hs)) == "token_alg_refused"
    none = jwt.encode({"sub": SUBJECT}, None, algorithm="none")  # type: ignore[arg-type]
    assert await _refused(_sign_in(issuer, id_token=none)) == "token_alg_refused"


async def test_token_signed_by_another_key_is_refused(issuer):
    other = ec.generate_private_key(ec.SECP256R1())
    now = int(time.time())
    forged = issuer.sign(
        {"iss": issuer.issuer, "sub": SUBJECT, "aud": CLIENT_ID, "exp": now + 60, "iat": now,
         "nonce": NONCE, "email": "ada@example.com"},
        key=other,
    )
    assert await _refused(_sign_in(issuer, id_token=forged)) == "token_invalid"


async def test_unknown_kid_refused_after_one_bounded_refetch(issuer):
    keys = issuer.keyset()
    token = issuer.sign({"sub": SUBJECT}, kid="rotated-away")
    with pytest.raises(admetos.AdmetosError):
        await admetos.verify_sign_in(token, issuer.access_token(), nonce=NONCE, cfg=config(), keys=keys)
    first = len(issuer.fetches)
    with pytest.raises(admetos.AdmetosError):
        await admetos.verify_sign_in(token, issuer.access_token(), nonce=NONCE, cfg=config(), keys=keys)
    assert len(issuer.fetches) == first  # no refetch storm


async def test_discovery_must_name_the_configured_issuer():
    liar = FakeIssuer(discovery_issuer="https://evil.test")
    reason = await _refused(_sign_in(liar))
    assert reason == "discovery_issuer_mismatch"


# ------------------------------------------------------------------ logout tokens


async def _logout(iss: FakeIssuer, token: str, now: float | None = None):
    return await admetos.verify_logout_token(token, cfg=config(), keys=iss.keyset(), now=now)


async def test_valid_logout_token(issuer):
    target = await _logout(issuer, issuer.logout_token())
    assert target.sid == "sid_1"
    assert target.sub == SUBJECT
    assert target.acceptable_until > time.time()


async def test_logout_token_sub_only(issuer):
    target = await _logout(issuer, issuer.logout_token(sid=DROP))
    assert target.sid is None and target.sub == SUBJECT


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"typ": "JWT"}, "token_typ_mismatch"),
        ({"events": DROP}, "logout_event_missing"),
        ({"events": {"other": {}}}, "logout_event_missing"),
        ({"events": {BACKCHANNEL: "yes"}}, "logout_event_missing"),
        ({"nonce": "abc"}, "logout_token_nonce"),
        ({"jti": DROP}, "token_invalid"),
        ({"iat": int(time.time()) - 600}, "logout_token_stale"),
        ({"sid": DROP, "sub": DROP}, "logout_target_missing"),
        ({"aud": "urn:admetos:app:marketer"}, "token_audience_mismatch"),
    ],
)
async def test_logout_token_refusals(issuer, kwargs, reason):
    assert await _refused(_logout(issuer, issuer.logout_token(**kwargs))) == reason


async def test_id_token_is_not_a_logout_token(issuer):
    assert await _refused(_logout(issuer, issuer.id_token())) == "token_typ_mismatch"


# ------------------------------------------------------------------ client auth


def test_client_authentication():
    cfg = config()
    assert admetos.client_authenticated(basic_auth(), cfg)
    assert not admetos.client_authenticated(basic_auth(secret="wrong"), cfg)
    assert not admetos.client_authenticated(basic_auth(client_id="other"), cfg)
    assert not admetos.client_authenticated("Bearer x", cfg)
    assert not admetos.client_authenticated(None, cfg)
    assert not admetos.client_authenticated("Basic !!!", cfg)


# ------------------------------------------------------------------ require_user


class _Req:
    def __init__(self, authorization: str) -> None:
        self.headers = {"authorization": authorization}


async def test_clerk_jwt_refused_when_admetos_on(monkeypatch, issuer):
    from backend import auth

    enable(monkeypatch, issuer)
    called = {}

    async def _clerk(token, request):  # pragma: no cover - must not run
        called["clerk"] = True

    monkeypatch.setattr(auth, "_resolve_clerk_jwt", _clerk)
    with pytest.raises(HTTPException) as ei:
        await auth.require_user(_Req("Bearer eyJhbGciOiJSUzI1NiJ9.e30.sig"))
    assert ei.value.status_code == 401
    assert "clerk" not in called


async def test_admetos_session_accepted_when_on(monkeypatch, issuer):
    from backend import auth
    from marketer.repos import admetos as repo
    from marketer.repos import users as users_repo

    enable(monkeypatch, issuer)

    async def _resolve(token, iss):
        return "adm_1" if token == "mks_good" and iss == issuer.issuer else None

    async def _get(uid):
        return User(id=uid, email="ada@example.com")

    monkeypatch.setattr(repo, "resolve_session", _resolve)
    monkeypatch.setattr(users_repo, "get", _get)
    ctx = await auth.require_user(_Req("Bearer mks_good"))
    assert ctx.user_id == "adm_1"
    with pytest.raises(HTTPException) as ei:
        await auth.require_user(_Req("Bearer mks_revoked"))
    assert ei.value.status_code == 401


async def test_suspended_user_session_refused(monkeypatch, issuer):
    from backend import auth
    from marketer.repos import admetos as repo
    from marketer.repos import users as users_repo

    enable(monkeypatch, issuer)

    async def _resolve(token, iss):
        return "adm_1"

    async def _get(uid):
        return User(id=uid, email="a@b.c", suspended_at=datetime.now(UTC))

    monkeypatch.setattr(repo, "resolve_session", _resolve)
    monkeypatch.setattr(users_repo, "get", _get)
    with pytest.raises(HTTPException) as ei:
        await auth.require_user(_Req("Bearer mks_good"))
    assert ei.value.status_code == 403


async def test_admetos_session_refused_and_clerk_used_when_off(monkeypatch):
    from backend import auth
    from marketer.config import settings

    monkeypatch.setattr(settings, "admetos_issuer", "")
    with pytest.raises(HTTPException) as ei:
        await auth.require_user(_Req("Bearer mks_anything"))
    assert ei.value.status_code == 401

    seen = {}

    async def _clerk(token, request):
        seen["token"] = token
        return auth.AuthCtx(user_id="user_clerk", email="")

    monkeypatch.setattr(auth, "_resolve_clerk_jwt", _clerk)
    ctx = await auth.require_user(_Req("Bearer clerk.jwt.token"))
    assert ctx.user_id == "user_clerk" and seen["token"] == "clerk.jwt.token"


class _BrowserReq:
    def __init__(self, cookies: dict[str, str], authorization: str = "") -> None:
        self.headers = {"authorization": authorization} if authorization else {}
        self.cookies = cookies


async def test_oauth_consent_refuses_clerk_when_admetos_on(monkeypatch, issuer):
    """The OAuth consent screen must not become a second human sign-in."""
    from backend import auth

    enable(monkeypatch, issuer)
    called = {}

    async def _clerk(token, request):  # pragma: no cover - must not run
        called["clerk"] = True
        return auth.AuthCtx(user_id="user_clerk", email="")

    monkeypatch.setattr(auth, "_resolve_clerk_jwt", _clerk)
    assert await auth.resolve_browser_session(_BrowserReq({"__session": "clerk.jwt"})) is None
    assert (
        await auth.resolve_browser_session(_BrowserReq({}, "Bearer eyJhbGciOiJSUzI1NiJ9.e30.sig"))
        is None
    )
    assert "clerk" not in called


async def test_oauth_consent_uses_admetos_session_cookie_when_on(monkeypatch, issuer):
    from backend import auth
    from marketer.repos import admetos as repo
    from marketer.repos import users as users_repo

    enable(monkeypatch, issuer)

    async def _resolve(token, iss):
        return "adm_1" if token == "mks_good" and iss == issuer.issuer else None

    async def _get(uid):
        return User(id=uid, email="ada@example.com")

    monkeypatch.setattr(repo, "resolve_session", _resolve)
    monkeypatch.setattr(users_repo, "get", _get)
    ctx = await auth.resolve_browser_session(
        _BrowserReq({auth.ADMETOS_SESSION_COOKIE: "mks_good"})
    )
    assert ctx is not None and ctx.user_id == "adm_1"
    assert (
        await auth.resolve_browser_session(_BrowserReq({auth.ADMETOS_SESSION_COOKIE: "mks_bad"}))
        is None
    )


async def test_oauth_consent_ignores_admetos_cookie_when_off(monkeypatch):
    from backend import auth
    from marketer.config import settings

    monkeypatch.setattr(settings, "admetos_issuer", "")
    assert (
        await auth.resolve_browser_session(_BrowserReq({auth.ADMETOS_SESSION_COOKIE: "mks_x"}))
        is None
    )


def test_backend_cookie_name_matches_web():
    from pathlib import Path

    from backend import auth

    web = Path(__file__).resolve().parent.parent / "web" / "lib" / "admetos" / "config.ts"
    assert f'SESSION_COOKIE = "{auth.ADMETOS_SESSION_COOKIE}"' in web.read_text()


# ------------------------------------------------------------------ routes


def _client() -> TestClient:
    from backend.main import create_app
    from backend.rate_limit import limiter

    limiter._storage.reset()
    return TestClient(create_app())


def test_routes_404_when_off(monkeypatch):
    from marketer.config import settings

    monkeypatch.setattr(settings, "admetos_issuer", "")
    client = _client()
    assert client.post("/api/v1/auth/admetos/session", json={}).status_code == 404
    assert client.post("/api/v1/auth/admetos/backchannel-logout", json={}).status_code == 404
    assert client.post("/api/v1/auth/admetos/session/end").status_code == 404


def test_session_route_requires_client_auth(monkeypatch, issuer):
    enable(monkeypatch, issuer)
    body = {"id_token": issuer.id_token(), "access_token": issuer.access_token(), "nonce": NONCE}
    client = _client()
    assert client.post("/api/v1/auth/admetos/session", json=body).status_code == 401
    res = client.post(
        "/api/v1/auth/admetos/session",
        json=body,
        headers={"authorization": basic_auth(secret="nope")},
    )
    assert res.status_code == 401


def test_session_route_signs_in(monkeypatch, issuer):
    from marketer.repos import admetos as repo

    enable(monkeypatch, issuer)
    seen = {}

    async def _sign_in(iss, ident):
        seen["ident"] = ident
        return repo.SignInOutcome(
            user_id="adm_1",
            session_token="mks_x",
            expires_at=datetime.now(UTC) + timedelta(days=7),
            linked=False,
            created=True,
        )

    monkeypatch.setattr(repo, "sign_in", _sign_in)
    res = _client().post(
        "/api/v1/auth/admetos/session",
        json={"id_token": issuer.id_token(), "access_token": issuer.access_token(), "nonce": NONCE},
        headers={"authorization": basic_auth()},
    )
    assert res.status_code == 200, res.text
    assert res.json()["session_token"] == "mks_x"
    assert seen["ident"].org.role == "admin"


def test_session_route_refuses_bad_tokens_without_detail(monkeypatch, issuer):
    enable(monkeypatch, issuer)
    res = _client().post(
        "/api/v1/auth/admetos/session",
        json={"id_token": issuer.id_token(nonce="z" * 32), "access_token": issuer.access_token(),
              "nonce": NONCE},
        headers={"authorization": basic_auth()},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "sign_in_refused"


def test_backchannel_route_refuses_replay(monkeypatch, issuer):
    from marketer.repos import admetos as repo

    enable(monkeypatch, issuer)
    seen_jtis: set[str] = set()
    revoked: list[tuple] = []

    async def _consume(iss, jti, until):
        if jti in seen_jtis:
            return False
        seen_jtis.add(jti)
        return True

    async def _revoke(iss, *, sid, sub):
        revoked.append((sid, sub))
        return 1

    monkeypatch.setattr(repo, "consume_logout_jti", _consume)
    monkeypatch.setattr(repo, "revoke", _revoke)
    client = _client()
    token = issuer.logout_token()
    headers = {"authorization": basic_auth()}
    first = client.post("/api/v1/auth/admetos/backchannel-logout", json={"logout_token": token},
                        headers=headers)
    assert first.status_code == 200 and first.json() == {"revoked": 1}
    again = client.post("/api/v1/auth/admetos/backchannel-logout", json={"logout_token": token},
                        headers=headers)
    assert again.status_code == 400
    bad = client.post("/api/v1/auth/admetos/backchannel-logout",
                      json={"logout_token": issuer.logout_token(nonce="n")}, headers=headers)
    assert bad.status_code == 400
    assert revoked == [("sid_1", SUBJECT)]


# ------------------------------------------------------------------ linking (repo, fake pool)


class _FakeConn:
    """Records every statement; answers the few lookups sign_in makes."""

    def __init__(self, *, linked_subject=None, email_matches=("user_victim",)) -> None:
        self.statements: list[str] = []
        self.in_tx = False
        self.tx_statements: list[str] = []
        self._email_matches = list(email_matches)
        self._linked_subject = linked_subject

    def transaction(self):
        conn = self

        class _Tx:
            async def __aenter__(self):
                conn.in_tx = True

            async def __aexit__(self, *exc):
                conn.in_tx = False
                return False

        return _Tx()

    def _record(self, sql: str) -> None:
        sql = " ".join(sql.split())
        self.statements.append(sql)
        if self.in_tx:
            self.tx_statements.append(sql)

    async def execute(self, sql, *args):
        self._record(sql)
        return "UPDATE 1"

    async def fetch(self, sql, *args):
        self._record(sql)
        return [{"id": i} for i in self._email_matches]

    async def fetchval(self, sql, *args):
        self._record(sql)
        if "from admetos_identities where issuer" in sql:
            return None  # first sign-in of this subject
        if "from admetos_identities where user_id" in sql:
            return self._linked_subject
        return None  # suspended_at


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Acq:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False

        return _Acq()


def _link_ident() -> admetos.Identity:
    return admetos.Identity(
        subject=SUBJECT, email="ada@example.com", email_verified=True, sid="sid_1",
        org=admetos.Org(**ORG),
    )


async def test_link_disables_webhooks_with_pats_and_sessions_in_one_transaction(monkeypatch):
    from marketer.repos import admetos as repo

    conn = _FakeConn()

    async def _pool():
        return _FakePool(conn)

    monkeypatch.setattr(repo, "get_pool", _pool)
    out = await repo.sign_in("https://accounts.admetos.test", _link_ident())
    assert out.linked and out.user_id == "user_victim"
    tx = conn.tx_statements
    webhooks = [s for s in tx if s.startswith("update webhook_endpoints set enabled = false")]
    assert len(webhooks) == 1
    assert not any(s.startswith("delete") for s in conn.statements)  # disabled, never deleted
    assert any(s.startswith("update personal_access_tokens set revoked_at") for s in tx)
    assert any(s.startswith("update admetos_sessions set revoked_at") for s in tx)


async def test_no_link_leaves_webhooks_alone(monkeypatch):
    from marketer.repos import admetos as repo

    conn = _FakeConn(email_matches=())  # no match: a new account is created

    async def _pool():
        return _FakePool(conn)

    monkeypatch.setattr(repo, "get_pool", _pool)
    out = await repo.sign_in("https://accounts.admetos.test", _link_ident())
    assert out.created and not out.linked
    assert not any("webhook_endpoints" in s for s in conn.statements)
