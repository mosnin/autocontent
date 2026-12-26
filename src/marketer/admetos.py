"""Sign in with Admetos: token verification for the backend.

Admetos is a standard OpenID Connect issuer. The web app runs the
authorization-code flow (PKCE S256, state, nonce, RFC 8707 ``resource``) and
hands the resulting tokens to this backend, which is the single verifier:

  * ID token: ES256, ``iss``, ``aud`` = our client id, ``exp``, ``azp``, the
    nonce the web app stored for this sign-in.
  * Access token: ``typ: at+jwt``, ES256, ``iss``, ``aud`` contains
    ``urn:admetos:app:marketer``, exactly one ``org`` object, same ``sub``.
  * Logout token (back-channel): ``typ: logout+jwt``, ``aud`` = client id,
    the back-channel ``events`` claim, no ``nonce``, ``iat`` within five
    minutes, a ``jti`` (replay is refused by the caller), ``sid`` or ``sub``.

Keys come from the issuer's discovery document, which must name the
configured issuer (OIDC Discovery 4.3). Only ES256 is accepted.

Off unless ADMETOS_ISSUER, ADMETOS_CLIENT_ID and ADMETOS_CLIENT_SECRET are all
set; see ``config()``.
"""
from __future__ import annotations

import hmac
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt.algorithms import ECAlgorithm

from .config import settings

APP_ID = "marketer"
APP_AUDIENCE = f"urn:admetos:app:{APP_ID}"

ALGORITHM = "ES256"
CLOCK_SKEW_S = 30
LOGOUT_TOKEN_MAX_AGE_S = 5 * 60
BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
ORG_ROLES = ("owner", "admin", "member")

_CACHE_TTL_S = 10 * 60
# A token naming an unknown kid triggers at most one JWKS refetch per window,
# so a stream of garbage tokens cannot turn into a stream of issuer requests.
_REFETCH_MIN_INTERVAL_S = 60


class AdmetosError(Exception):
    """A refusal. ``reason`` is a short code, safe to log; never token data."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AdmetosConfig:
    issuer: str
    client_id: str
    client_secret: str
    audience: str = APP_AUDIENCE


def config() -> AdmetosConfig | None:
    """The configuration, or None when Admetos is off (any of the three unset)."""
    issuer = settings.admetos_issuer.strip().rstrip("/")
    client_id = settings.admetos_client_id.strip()
    client_secret = settings.admetos_client_secret.strip()
    if not issuer or not client_id or not client_secret:
        return None
    return AdmetosConfig(issuer=issuer, client_id=client_id, client_secret=client_secret)


def verify_deployment_identity() -> None:
    """An opted-in managed API cannot start in the legacy sign-in mode."""
    if not settings.admetos_required:
        return
    from urllib.parse import urlsplit  # noqa: PLC0415

    cfg = config()
    if cfg is None:
        raise RuntimeError("Admetos sign-in is required. Check the three identity settings.")
    url = urlsplit(cfg.issuer)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment):
        raise RuntimeError("Admetos sign-in requires a trusted HTTPS issuer.")


def enabled() -> bool:
    return config() is not None


@dataclass(frozen=True)
class Org:
    id: str
    slug: str
    name: str
    role: str
    # The token's place among membership changes (admetos_members.membership_change_applies).
    membership_version: int | None = None


@dataclass(frozen=True)
class Identity:
    subject: str
    email: str
    email_verified: bool
    sid: str | None
    org: Org
    # The access token's iat (epoch seconds): a sign-in whose token predates
    # a removal from its org is refused.
    issued_at: float | None = None


@dataclass(frozen=True)
class LogoutTarget:
    sid: str | None
    sub: str | None
    jti: str
    acceptable_until: float  # epoch seconds; the jti record may be pruned after


# --------------------------------------------------------------------- keys

Fetch = Callable[[str], Awaitable[dict[str, Any]]]


async def _http_get_json(url: str) -> dict[str, Any]:
    from .admetos_bus import trace_headers  # noqa: PLC0415 - avoids an import cycle

    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        res = await client.get(url, headers={"accept": "application/json", **trace_headers()})
    if res.status_code != 200:
        raise AdmetosError("issuer_unreachable")
    body = res.json()
    if not isinstance(body, dict):
        raise AdmetosError("issuer_invalid")
    return body


class KeySet:
    """Discovery + JWKS for one issuer, cached, refreshed on an unknown kid."""

    def __init__(self, issuer: str, fetch: Fetch | None = None) -> None:
        self.issuer = issuer
        self._fetch = fetch or _http_get_json
        self._jwks_uri: str | None = None
        self._keys: dict[str, Any] = {}
        self._loaded_at = 0.0
        self._last_fetch = 0.0

    async def _load(self) -> None:
        doc = await self._fetch(f"{self.issuer}/.well-known/openid-configuration")
        if str(doc.get("issuer", "")).rstrip("/") != self.issuer:
            raise AdmetosError("discovery_issuer_mismatch")
        jwks_uri = doc.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not jwks_uri.startswith(("https://", "http://")):
            raise AdmetosError("discovery_invalid")
        jwks = await self._fetch(jwks_uri)
        keys: dict[str, Any] = {}
        for jwk in jwks.get("keys", []) if isinstance(jwks.get("keys"), list) else []:
            if not isinstance(jwk, dict) or jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
                continue
            if jwk.get("use") not in (None, "sig") or jwk.get("alg") not in (None, ALGORITHM):
                continue
            kid = jwk.get("kid")
            if not isinstance(kid, str) or not kid:
                continue
            try:
                keys[kid] = ECAlgorithm.from_jwk(json.dumps(jwk))
            except Exception:  # noqa: BLE001, S112 — a malformed key is skipped, not fatal
                continue
        self._jwks_uri = jwks_uri
        self._keys = keys
        self._loaded_at = self._last_fetch = time.monotonic()

    async def ready(self) -> bool:
        """Reuse the issuer and key checks used by real signed-in sessions."""
        if not self._keys or time.monotonic() - self._loaded_at > _CACHE_TTL_S:
            await self._load()
        return bool(self._keys)

    async def key(self, kid: str | None) -> Any:
        if not kid:
            raise AdmetosError("token_kid_missing")
        now = time.monotonic()
        if not self._keys or now - self._loaded_at > _CACHE_TTL_S or kid not in self._keys and now - self._last_fetch > _REFETCH_MIN_INTERVAL_S:
            await self._load()
        key = self._keys.get(kid)
        if key is None:
            raise AdmetosError("token_key_unknown")
        return key


_keysets: dict[str, KeySet] = {}


def keyset(issuer: str) -> KeySet:
    ks = _keysets.get(issuer)
    if ks is None:
        ks = _keysets[issuer] = KeySet(issuer)
    return ks


def reset_caches() -> None:
    """Tests swap issuers between cases; production never calls this."""
    _keysets.clear()


# --------------------------------------------------------------- verification

async def _decode(
    token: str,
    keys: KeySet,
    *,
    issuer: str,
    audience: str,
    typ: str | None,
    require: list[str],
) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") != 2:
        raise AdmetosError("token_malformed")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as e:
        raise AdmetosError("token_malformed") from e
    # Refuse anything but ES256 before a key is even looked up (no `none`, no
    # HS256-with-the-public-key confusion).
    if header.get("alg") != ALGORITHM:
        raise AdmetosError("token_alg_refused")
    if typ is not None:
        got = str(header.get("typ", "")).lower()
        if got not in (typ, f"application/{typ}"):
            raise AdmetosError("token_typ_mismatch")
    key = await keys.key(header.get("kid"))
    try:
        return jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=issuer,
            audience=audience,
            leeway=CLOCK_SKEW_S,
            options={"require": require},
        )
    except jwt.ExpiredSignatureError as e:
        raise AdmetosError("token_expired") from e
    except jwt.InvalidAudienceError as e:
        raise AdmetosError("token_audience_mismatch") from e
    except jwt.InvalidIssuerError as e:
        raise AdmetosError("token_issuer_mismatch") from e
    except jwt.PyJWTError as e:
        raise AdmetosError("token_invalid") from e


def _str(value: Any, limit: int = 256) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def parse_org(value: Any) -> Org:
    """Exactly one org object (an array, or a machine token's role, is refused)."""
    if not isinstance(value, dict):
        raise AdmetosError("org_invalid")
    fields = {k: value.get(k) for k in ("id", "slug", "name", "role")}
    if not all(isinstance(v, str) and v for v in fields.values()):
        raise AdmetosError("org_invalid")
    if fields["role"] not in ORG_ROLES:
        raise AdmetosError("org_role_refused")
    return Org(
        id=fields["id"][:128],
        slug=fields["slug"][:64],
        name=fields["name"][:200],
        role=fields["role"],
        membership_version=_membership_version(value.get("membershipVersion")),
    )


def _membership_version(value: Any) -> int | None:
    from .admetos_members import read_membership_version  # noqa: PLC0415 - avoids an import cycle

    return read_membership_version(value)


async def verify_sign_in(
    id_token: str,
    access_token: str,
    *,
    nonce: str,
    cfg: AdmetosConfig,
    keys: KeySet | None = None,
) -> Identity:
    """Verify the ID token and access token from one code exchange."""
    keys = keys or keyset(cfg.issuer)
    if not nonce:
        raise AdmetosError("nonce_missing")

    claims = await _decode(
        id_token,
        keys,
        issuer=cfg.issuer,
        audience=cfg.client_id,
        typ=None,
        require=["iss", "sub", "aud", "exp", "iat"],
    )
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    # OIDC Core 3.1.3.7: with several audiences azp is required, and when
    # present it must be us.
    if len(audiences) > 1 and "azp" not in claims:
        raise AdmetosError("azp_missing")
    if "azp" in claims and claims["azp"] != cfg.client_id:
        raise AdmetosError("azp_mismatch")
    got_nonce = claims.get("nonce")
    if not isinstance(got_nonce, str) or not hmac.compare_digest(got_nonce, nonce):
        raise AdmetosError("nonce_mismatch")
    subject = _str(claims.get("sub"))
    if not subject:
        raise AdmetosError("subject_missing")
    email = _str(claims.get("email"), 320)
    if not email or "@" not in email:
        raise AdmetosError("email_missing")

    access = await _decode(
        access_token,
        keys,
        issuer=cfg.issuer,
        audience=cfg.audience,
        typ="at+jwt",
        require=["iss", "sub", "aud", "exp"],
    )
    if access.get("sub") != subject:
        raise AdmetosError("subject_mismatch")
    if "client_id" in access and access["client_id"] != cfg.client_id:
        raise AdmetosError("client_mismatch")
    if "app" in access and access["app"] != APP_ID:
        raise AdmetosError("app_mismatch")
    org = parse_org(access.get("org"))

    return Identity(
        subject=subject,
        email=email.lower(),
        # The boolean true only; a string "true" is not a verification.
        email_verified=claims.get("email_verified") is True,
        sid=_str(claims.get("sid")) or _str(access.get("sid")),
        org=org,
        issued_at=float(access["iat"]) if isinstance(access.get("iat"), (int, float)) else None,
    )


async def verify_logout_token(
    logout_token: str,
    *,
    cfg: AdmetosConfig,
    keys: KeySet | None = None,
    now: float | None = None,
) -> LogoutTarget:
    """OIDC Back-Channel Logout 1.0 section 2.6. Replay is the caller's (jti)."""
    keys = keys or keyset(cfg.issuer)
    claims = await _decode(
        logout_token,
        keys,
        issuer=cfg.issuer,
        audience=cfg.client_id,
        typ="logout+jwt",
        require=["iss", "aud", "iat", "jti"],
    )
    events = claims.get("events")
    if not isinstance(events, dict) or not isinstance(events.get(BACKCHANNEL_EVENT), dict):
        raise AdmetosError("logout_event_missing")
    # A nonce marks an ID token; accepting one would let an ID token be
    # replayed as a logout.
    if "nonce" in claims:
        raise AdmetosError("logout_token_nonce")
    iat = claims.get("iat")
    now = time.time() if now is None else now
    if not isinstance(iat, (int, float)) or iat > now + CLOCK_SKEW_S:
        raise AdmetosError("logout_token_iat")
    if now - iat > LOGOUT_TOKEN_MAX_AGE_S + CLOCK_SKEW_S:
        raise AdmetosError("logout_token_stale")
    jti = _str(claims.get("jti"))
    if not jti:
        raise AdmetosError("logout_token_jti")
    sid = _str(claims.get("sid"))
    sub = _str(claims.get("sub"))
    if not sid and not sub:
        raise AdmetosError("logout_target_missing")
    return LogoutTarget(
        sid=sid,
        sub=sub,
        jti=jti,
        acceptable_until=float(iat) + LOGOUT_TOKEN_MAX_AGE_S + CLOCK_SKEW_S,
    )


# ----------------------------------------------------------- access tokens

ACCESS_TOKEN_MAX_LIFETIME_S = 5 * 60
AGENT_ID_PREFIX = "agt_"


@dataclass(frozen=True)
class Principal:
    """Who an Admetos access token speaks for at Marketer's API.

    ``kind`` is ``person`` (a member of the org, through Marketer's own
    clients or the org's MCP gateway) or ``agent`` (an agent Govern verified,
    acting in its own name). Machine tokens (``org.role == "app"``) are not
    principals here: they speak for an app, never for a person or an agent.
    """

    kind: str
    subject: str
    org: Org
    scopes: frozenset[str]
    agent_id: str | None = None
    agent_name: str | None = None
    issued_at: float | None = None


def looks_like_access_token(token: str) -> bool:
    """A JWT whose header says ``typ: at+jwt``. Cheap, unverified: it only
    decides which verifier to run."""
    if not isinstance(token, str) or token.count(".") != 2:
        return False
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        return False
    return str(header.get("typ", "")).lower() in ("at+jwt", "application/at+jwt")


async def verify_access_token(
    token: str, *, cfg: AdmetosConfig, keys: KeySet | None = None, now: float | None = None
) -> Principal:
    """An Admetos access token for Marketer's audience (Admetos
    docs/specs/tokens.md): ES256, ``typ: at+jwt``, our issuer, ``aud``
    naming ``urn:admetos:app:marketer``, unexpired, at most five minutes
    from ``iat`` to ``exp``, exactly one org. A person's token carries a
    member role; an agent's carries ``role: agent``, ``sub: agent:<id>``, an
    ``agent`` object, exactly our audience and no person scope."""
    keys = keys or keyset(cfg.issuer)
    claims = await _decode(
        token, keys, issuer=cfg.issuer, audience=cfg.audience, typ="at+jwt",
        require=["iss", "sub", "aud", "exp", "iat"],
    )
    iat, exp = claims.get("iat"), claims.get("exp")
    if not isinstance(iat, (int, float)) or not isinstance(exp, (int, float)):
        raise AdmetosError("token_times_invalid")
    if exp - iat > ACCESS_TOKEN_MAX_LIFETIME_S:
        raise AdmetosError("token_lifetime_too_long")
    current = time.time() if now is None else now
    if iat > current + CLOCK_SKEW_S:
        raise AdmetosError("token_not_yet_valid")
    if "app" in claims and claims["app"] not in (APP_ID, "govern", "mcp"):
        raise AdmetosError("app_mismatch")
    subject = _str(claims.get("sub"))
    if not subject:
        raise AdmetosError("subject_missing")
    raw_scope = claims.get("scope")
    scopes = frozenset(raw_scope.split()) if isinstance(raw_scope, str) else frozenset()
    org_claim = claims.get("org")
    role = org_claim.get("role") if isinstance(org_claim, dict) else None

    if role == "agent":
        aud = claims.get("aud")
        if aud != cfg.audience and aud != [cfg.audience]:
            raise AdmetosError("agent_audience")
        agent = claims.get("agent")
        if not isinstance(agent, dict):
            raise AdmetosError("agent_missing")
        agent_id = _str(agent.get("id"), 128)
        agent_name = _str(agent.get("name"), 200)
        if not agent_id or not agent_id.startswith(AGENT_ID_PREFIX) or not agent_name:
            raise AdmetosError("agent_invalid")
        if subject != f"agent:{agent_id}":
            raise AdmetosError("agent_subject_mismatch")
        if "act" in claims or "sid" in claims:
            raise AdmetosError("agent_shape")
        if scopes & {"openid", "profile", "email", "offline_access", "org:admin"}:
            raise AdmetosError("agent_person_scope")
        fields = {k: org_claim.get(k) for k in ("id", "slug", "name")}
        if not all(isinstance(v, str) and v for v in fields.values()):
            raise AdmetosError("org_invalid")
        org = Org(id=fields["id"][:128], slug=fields["slug"][:64], name=fields["name"][:200], role="agent")
        return Principal(kind="agent", subject=subject, org=org, scopes=scopes,
                         agent_id=agent_id, agent_name=agent_name, issued_at=float(iat))

    # A machine token (role "app") or anything else is refused by parse_org.
    org = parse_org(org_claim)
    if subject.startswith("agent:") or "agent" in claims:
        raise AdmetosError("agent_shape")
    return Principal(kind="person", subject=subject, org=org, scopes=scopes, issued_at=float(iat))


def client_authenticated(authorization: str | None, cfg: AdmetosConfig) -> bool:
    """HTTP Basic with the web client's id and secret (RFC 6749 2.3.1).

    The web app's server-to-server calls (start a session, forward a
    back-channel logout) authenticate with the credential both sides already
    hold, so no extra shared secret is needed.
    """
    import base64
    from urllib.parse import unquote

    if not authorization or not authorization.lower().startswith("basic "):
        return False
    try:
        raw = base64.b64decode(authorization.split(" ", 1)[1], validate=True).decode("utf-8")
    except Exception:  # noqa: BLE001
        return False
    client_id, sep, secret = raw.partition(":")
    if not sep:
        return False
    id_ok = hmac.compare_digest(unquote(client_id).encode(), cfg.client_id.encode())
    secret_ok = hmac.compare_digest(unquote(secret).encode(), cfg.client_secret.encode())
    return id_ok and secret_ok
