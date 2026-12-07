"""A fake Admetos issuer for offline tests: an ES256 key, discovery, JWKS,
and helpers that mint ID, access and logout tokens with any claim or header
overridden. Nothing here touches the network."""
from __future__ import annotations

import json
import secrets
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from marketer import admetos

ISSUER = "https://accounts.admetos.test"
CLIENT_ID = "client_marketer_web"
CLIENT_SECRET = "test-client-secret-not-real"
NONCE = "n" * 32
SUBJECT = "usr_ada"
BACKCHANNEL = "http://schemas.openid.net/event/backchannel-logout"
ORG = {"id": "org_1", "slug": "acme", "name": "Acme", "role": "admin"}


class FakeIssuer:
    def __init__(self, issuer: str = ISSUER, discovery_issuer: str | None = None) -> None:
        self.issuer = issuer
        self.discovery_issuer = discovery_issuer or issuer
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.kid = "k1"
        self.fetches: list[str] = []

    def jwk(self) -> dict[str, Any]:
        jwk = json.loads(ECAlgorithm.to_jwk(self.key.public_key()))
        return {**jwk, "kid": self.kid, "alg": "ES256", "use": "sig"}

    async def fetch(self, url: str) -> dict[str, Any]:
        self.fetches.append(url)
        if url == f"{self.issuer}/.well-known/openid-configuration":
            return {
                "issuer": self.discovery_issuer,
                "authorization_endpoint": f"{self.issuer}/oauth2/authorize",
                "token_endpoint": f"{self.issuer}/oauth2/token",
                "jwks_uri": f"{self.issuer}/.well-known/jwks.json",
            }
        if url == f"{self.issuer}/.well-known/jwks.json":
            return {"keys": [self.jwk()]}
        raise AssertionError(f"unexpected fetch {url}")

    def keyset(self) -> admetos.KeySet:
        return admetos.KeySet(self.issuer, fetch=self.fetch)

    def sign(
        self,
        claims: dict[str, Any],
        *,
        typ: str | None = None,
        key: Any = None,
        kid: str | None = None,
        alg: str = "ES256",
    ) -> str:
        headers: dict[str, Any] = {"kid": kid or self.kid}
        if typ:
            headers["typ"] = typ
        return jwt.encode(claims, key or self.key, algorithm=alg, headers=headers)

    def id_token(self, **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": SUBJECT,
            "aud": CLIENT_ID,
            "exp": now + 300,
            "iat": now,
            "nonce": NONCE,
            "sid": "sid_1",
            "email": "Ada@Example.com",
            "email_verified": True,
            "org": ORG,
        }
        claims.update(overrides)
        return self.sign({k: v for k, v in claims.items() if v is not _DROP})

    def access_token(self, typ: str = "at+jwt", **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": SUBJECT,
            "aud": [admetos.APP_AUDIENCE, f"{self.issuer}/oauth2/userinfo"],
            "exp": now + 900,
            "iat": now,
            "jti": secrets.token_hex(8),
            "client_id": CLIENT_ID,
            "app": admetos.APP_ID,
            "scope": "openid profile email org:read",
            "org": ORG,
            "sid": "sid_1",
        }
        claims.update(overrides)
        return self.sign({k: v for k, v in claims.items() if v is not _DROP}, typ=typ)

    def logout_token(self, typ: str = "logout+jwt", **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "iat": now,
            "jti": secrets.token_hex(8),
            "sub": SUBJECT,
            "sid": "sid_1",
            "events": {BACKCHANNEL: {}},
        }
        claims.update(overrides)
        return self.sign({k: v for k, v in claims.items() if v is not _DROP}, typ=typ)


class _Drop:
    def __repr__(self) -> str:
        return "DROP"


_DROP: Any = _Drop()
DROP = _DROP


def config() -> admetos.AdmetosConfig:
    return admetos.AdmetosConfig(issuer=ISSUER, client_id=CLIENT_ID, client_secret=CLIENT_SECRET)


def enable(monkeypatch, issuer: FakeIssuer) -> None:
    """Turn Admetos on for the process and point it at the fake issuer."""
    from marketer.config import settings

    monkeypatch.setattr(settings, "admetos_issuer", issuer.issuer)
    monkeypatch.setattr(settings, "admetos_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "admetos_client_secret", CLIENT_SECRET)
    admetos.reset_caches()
    admetos._keysets[issuer.issuer] = issuer.keyset()


def basic_auth(client_id: str = CLIENT_ID, secret: str = CLIENT_SECRET) -> str:
    import base64

    return "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()
