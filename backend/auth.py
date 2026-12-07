"""Bearer auth.

Acceptable bearer formats:
  - ``mkt_...`` — a personal access token (see ``marketer.repos.tokens``).
    Looked up by sha256(plaintext). Used by the CLI, MCP server, and any
    external agent driving the API without a browser session.
  - ``mks_...`` — an Admetos web session (see ``marketer.repos.admetos``),
    accepted only while Sign in with Admetos is configured.
  - Anything else is treated as a Clerk session JWT, verified against
    Clerk's JWKS. On first sight we upsert the user row so FK references
    hold. Refused while Sign in with Admetos is configured.

Rate limiting on auth failures
-------------------------------
When either the PAT or JWT branch rejects a bearer token we consume one token
from a per-IP bucket (20 failures / minute) via the shared slowapi limiter.
This ensures brute-force PAT enumeration is throttled even before any route
decorator fires.  The bucket key is the client IP (first X-Forwarded-For hop behind the
ingress, else the socket peer) so it cannot be
bypassed by rotating bearer strings.
"""
from __future__ import annotations

from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request, status
from jwt import PyJWKClient
from limits import parse as parse_limit

from marketer import admetos
from marketer.config import settings
from marketer.repos import admetos as admetos_repo
from marketer.repos import tokens as tokens_repo
from marketer.repos import users as users_repo

_jwks_client: PyJWKClient | None = None

# Per-IP bucket for authentication failures: 20 bad attempts per minute.
_AUTH_FAILURE_LIMIT = parse_limit("20/minute")
_AUTH_FAILURE_SCOPE = "auth_failure"


def _jwks() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        if not settings.clerk_jwks_url:
            raise RuntimeError("MARKETER_CLERK_JWKS_URL not set")
        _jwks_client = PyJWKClient(settings.clerk_jwks_url, cache_keys=True)
    return _jwks_client


def _expected_issuer() -> str | None:
    """The issuer we require on Clerk JWTs.

    Prefers the explicit ``MARKETER_CLERK_ISSUER``. When that's unset we
    derive it from the JWKS URL: Clerk's ``iss`` claim is the Frontend API
    origin and the JWKS lives at ``{iss}/.well-known/jwks.json``, so
    stripping that suffix yields the issuer for free. This makes issuer
    verification the default even when only the JWKS URL is configured, so a
    token signed by a *different* Clerk instance's key can't be replayed
    here. Returns None only when we genuinely can't determine an issuer, in
    which case issuer verification is skipped (fail-open, as before).
    """
    if settings.clerk_issuer:
        return settings.clerk_issuer
    url = settings.clerk_jwks_url.strip()
    suffix = "/.well-known/jwks.json"
    if url.endswith(suffix):
        return url[: -len(suffix)]
    return None


@dataclass
class AuthCtx:
    user_id: str
    email: str
    role: str = "user"


@dataclass
class AdminCtx:
    """Privileged request context. Carries request metadata so every admin
    action can be attributed in the audit log (actor, IP, user-agent)."""

    user_id: str
    email: str
    ip: str
    user_agent: str


def _consume_failure_token(request: Request) -> None:
    """Consume one token from the per-IP auth-failure rate-limit bucket.

    Imported lazily to avoid a circular import at module load time
    (rate_limit → config; auth → rate_limit).

    Raises 429 immediately if the bucket is exhausted (hit() returns False).
    The hit is consumed even on success so each failure still counts.

    If the request object does not have a ``client`` attribute (e.g. in unit
    tests using a lightweight fake request) the call is a no-op so existing
    tests that bypass rate-limiting continue to work unchanged.
    """
    if not hasattr(request, "client"):
        return

    from .rate_limit import client_ip, limiter  # local import avoids circular dependency

    ip = client_ip(request)
    allowed = limiter.limiter.hit(_AUTH_FAILURE_LIMIT, ip, _AUTH_FAILURE_SCOPE)
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many failed auth attempts — try again later",
        )


async def _resolve_pat(token: str, request: Request) -> AuthCtx:
    pat = await tokens_repo.get_by_token(token)
    if pat is None:
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
    # The PAT carries no email; trust the existing user row.
    user = await users_repo.get(pat.user_id)
    if user is None:
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token owner no longer exists")
    _reject_if_suspended(user)
    return AuthCtx(user_id=pat.user_id, email=user.email, role=user.role)


async def _resolve_clerk_jwt(token: str, request: Request) -> AuthCtx:
    try:
        signing_key = _jwks().get_signing_key_from_jwt(token).key
        # Issuer is verified whenever we can determine it — explicitly via
        # MARKETER_CLERK_ISSUER, or derived from the JWKS URL (see
        # _expected_issuer) — so a token from a different Clerk instance's
        # key is rejected. Audience is verified only when
        # MARKETER_CLERK_AUDIENCE is set; set it in production to also reject
        # a token minted for a *different frontend on the same* instance.
        issuer = _expected_issuer()
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256"],
            issuer=issuer,
            audience=settings.clerk_audience or None,
            options={
                "verify_aud": bool(settings.clerk_audience),
                "verify_iss": issuer is not None,
            },
        )
    except jwt.PyJWTError as e:
        _consume_failure_token(request)
        # Don't echo library internals to the client; log them instead.
        import logging

        logging.getLogger(__name__).info("JWT rejected: %s", e)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from e

    user_id = claims.get("sub")
    email = claims.get("email") or claims.get("primary_email_address") or ""
    if not user_id:
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing sub claim")

    user = await users_repo.upsert(user_id, email)
    _reject_if_suspended(user)
    return AuthCtx(user_id=user_id, email=email, role=user.role)


def _reject_if_suspended(user) -> None:
    """A suspended account is refused every request (defense in depth: the
    check lives in the auth path, not just the UI)."""
    if getattr(user, "suspended_at", None) is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "account suspended — contact support",
        )


async def _resolve_admetos_session(token: str, request: Request) -> AuthCtx:
    cfg = admetos.config()
    user_id = await admetos_repo.resolve_session(token, cfg.issuer) if cfg else None
    user = await users_repo.get(user_id) if user_id else None
    if user is None:
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired session")
    _reject_if_suspended(user)
    return AuthCtx(user_id=user.id, email=user.email, role=user.role)


async def require_user(request: Request) -> AuthCtx:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    token = auth.split(" ", 1)[1]

    if token.startswith(tokens_repo.TOKEN_PREFIX):
        return await _resolve_pat(token, request)
    # Sign in with Admetos: when configured it is the ONLY human sign-in, so
    # a Clerk JWT is refused outright (PATs above stay valid: they are API
    # keys a signed-in user minted, not a sign-in). When it is not
    # configured, Admetos sessions do not exist and Clerk works as before.
    if admetos.enabled():
        if token.startswith(admetos_repo.SESSION_PREFIX):
            return await _resolve_admetos_session(token, request)
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in with Admetos")
    if token.startswith(admetos_repo.SESSION_PREFIX):
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    return await _resolve_clerk_jwt(token, request)


async def require_admin(request: Request) -> AdminCtx:
    """Privileged dependency: valid auth AND role == 'admin'.

    Returns an AdminCtx enriched with request metadata for the audit log.
    A non-admin gets 403 (not 404) — admins are a known, small set and the
    obfuscation buys nothing while complicating support. The role is read
    from the DB on every call (no role claim is trusted from the token)."""
    ctx = await require_user(request)
    if ctx.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin access required")

    from .rate_limit import client_ip

    return AdminCtx(
        user_id=ctx.user_id,
        email=ctx.email,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:512],
    )


CurrentUser = Depends(require_user)
CurrentAdmin = Depends(require_admin)
