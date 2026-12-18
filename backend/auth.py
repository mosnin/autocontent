"""Bearer auth.

Acceptable bearer formats:
  - ``mkt_...`` — a personal access token (see ``marketer.repos.tokens``).
    Looked up by sha256(plaintext). Used by the CLI, MCP server, and any
    external agent driving the API without a browser session.
  - ``mks_...`` — an Admetos web session (see ``marketer.repos.admetos``),
    accepted only while Sign in with Admetos is configured.
  - An Admetos access token (``typ: at+jwt``, ES256, audience
    ``urn:admetos:app:marketer``, at most five minutes long), accepted only
    while Sign in with Admetos is configured. A person's token acts as that
    person's Marketer account in the token's org (a person has one account
    per org, and records never leave it); an agent's token acts for the one
    account its org maps to, never as an admin. Either way the token's scopes bound it: ``context:read`` to read,
    ``context:write`` to change anything. A person's token is refused (401)
    unless that person has an account in the token's org, and (403) unless
    that account is still recorded as a member there. The hosted MCP endpoint
    (``backend/mcp_endpoint.py``) accepts these and PATs only, through
    ``resolve_mcp_caller``.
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

from marketer import actor, admetos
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
    # Set when an Admetos agent token made the request: the agent acts for
    # the account, under its own name, and is never a person (it cannot
    # approve what policy says a person approves).
    agent_id: str | None = None
    agent_name: str | None = None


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


_READ_METHODS = {"GET", "HEAD", "OPTIONS"}

# Why an agent's token reaches no account. Marketer keeps an account per
# person and has no shared workspace an agent could act in.
AGENT_REFUSED_NONE = "no one in this workspace has a Marketer account an agent can act in"
AGENT_REFUSED_MANY = (
    "more than one person in this workspace uses Marketer, and each keeps their own "
    "account, so an agent has no account to act in"
)


def require_person(ctx: AuthCtx, what: str) -> None:
    """Refuse an Admetos agent token where policy says a person decides."""
    if ctx.agent_id is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"a person {what}; an agent cannot")


async def _verify_admetos_access_token(token: str, request: Request) -> admetos.Principal:
    """Verify an Admetos access token. Every refusal is a bare 401 with no
    token contents; the reason code is logged."""
    cfg = admetos.config()
    if cfg is None:
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    try:
        return await admetos.verify_access_token(token, cfg=cfg)
    except admetos.AdmetosError as e:
        _consume_failure_token(request)
        import logging

        logging.getLogger(__name__).info("admetos access token refused: %s", e.reason)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from e


async def _ctx_for_principal(principal: admetos.Principal, request: Request) -> AuthCtx:
    """The Marketer account a verified principal acts for. Never creates an
    account and never widens a role: a person must already have signed in to
    Marketer with Admetos under the token's org; an agent acts for the one
    account its org maps to, never as an admin."""
    cfg = admetos.config()
    assert cfg is not None  # verified above, so Admetos is on
    # The org uninstalled Marketer or was deleted (marketer.admetos_lifecycle).
    if await admetos_repo.org_end(principal.org.id) is not None:
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    if principal.kind == "person":
        user_id = await admetos_repo.user_for_subject(
            cfg.issuer, principal.subject, principal.org.id)
        user = await users_repo.get(user_id) if user_id else None
        if user is None:
            _consume_failure_token(request)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in to Marketer with Admetos first")
        # Admetos removed this person from the org after the token was issued.
        # Or the token predates the newest membership change applied for them.
        if await admetos_repo.membership_ended(
                principal.org.id, principal.subject, principal.issued_at,
                principal.org.membership_version):
            _consume_failure_token(request)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
        # The account is not recorded as a member of the token's org.
        if not await admetos_repo.person_in_org(user.id, principal.org.id, principal.subject):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this workspace")
        _reject_if_suspended(user)
        return AuthCtx(user_id=user.id, email=user.email, role=user.role)

    # Accounts revoked this agent, or Govern stopped or deleted it.
    if principal.agent_id and await admetos_repo.agent_blocked(principal.org.id, principal.agent_id):
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    # Marketer keeps records per person, and an agent token names no person,
    # so an agent acts only where one person's account is the workspace's.
    users = await admetos_repo.users_for_org(principal.org.id)
    user = await users_repo.get(users[0]) if len(users) == 1 else None
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, AGENT_REFUSED_MANY if len(users) > 1
                            else AGENT_REFUSED_NONE)
    _reject_if_suspended(user)
    # Never an admin: an agent acts with the account's ordinary permissions.
    return AuthCtx(user_id=user.id, email=user.email, role="user",
                   agent_id=principal.agent_id, agent_name=principal.agent_name)


async def _resolve_admetos_access_token(token: str, request: Request) -> AuthCtx:
    """A person's or an agent's Admetos access token at the REST API:
    ``context:read`` to read, ``context:write`` to change anything."""
    principal = await _verify_admetos_access_token(token, request)
    method = getattr(request, "method", "GET").upper()
    needed = "context:read" if method in _READ_METHODS else "context:write"
    if needed not in principal.scopes:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"token lacks {needed}")
    return await _ctx_for_principal(principal, request)


MCP_SCOPES = frozenset({"context:read", "context:write"})


@dataclass
class McpCaller:
    """Who a hosted MCP request speaks for, and what it may do there."""

    ctx: AuthCtx
    token: str
    # The scopes the connection holds: the token's for an Admetos token,
    # every scope for the owner's personal access token. A tool runs only
    # when these include its scope, and the API checks again on the call.
    scopes: frozenset[str]
    kind: str  # "pat", "person" or "agent"


async def resolve_mcp_caller(request: Request) -> McpCaller:
    """Authenticate a hosted MCP request: a personal access token, or (while
    Sign in with Admetos is configured) an Admetos ``at+jwt`` access token.
    Web sessions and Clerk JWTs are not MCP credentials."""
    caller = await _resolve_mcp_caller(request)
    actor.bind(caller.ctx.agent_id, caller.ctx.agent_name)
    return caller


async def _resolve_mcp_caller(request: Request) -> McpCaller:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    token = auth.split(" ", 1)[1].strip()
    if token.startswith(tokens_repo.TOKEN_PREFIX):
        return McpCaller(ctx=await _resolve_pat(token, request), token=token,
                         scopes=MCP_SCOPES, kind="pat")
    if admetos.enabled() and admetos.looks_like_access_token(token):
        principal = await _verify_admetos_access_token(token, request)
        scopes = principal.scopes & MCP_SCOPES
        if not scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "token lacks context:read")
        ctx = await _ctx_for_principal(principal, request)
        return McpCaller(ctx=ctx, token=token, scopes=frozenset(scopes), kind=principal.kind)
    _consume_failure_token(request)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")


async def require_user(request: Request) -> AuthCtx:
    """The caller, with the Admetos agent it is (if any) bound for the rest
    of the request, so what the agent makes is recorded as the agent's
    (``marketer.actor``)."""
    ctx = await _require_user(request)
    actor.bind(ctx.agent_id, ctx.agent_name)
    return ctx


async def _require_user(request: Request) -> AuthCtx:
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
        if admetos.looks_like_access_token(token):
            return await _resolve_admetos_access_token(token, request)
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in with Admetos")
    if token.startswith(admetos_repo.SESSION_PREFIX):
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    return await _resolve_clerk_jwt(token, request)


# Clerk sets the session JWT in a `__session` cookie on the application
# origin. Browser-facing pages served by this app (the OAuth consent screen)
# are reached by navigation, not by fetch, so there is no Authorization
# header to read - the cookie is the session.
SESSION_COOKIE = "__session"
# Under Sign in with Admetos the web app keeps the opaque `mks_` session in
# this httpOnly cookie instead (web/lib/admetos/config.ts SESSION_COOKIE).
# The frontend rewrites /oauth/* same-origin, so the consent screen gets it.
ADMETOS_SESSION_COOKIE = "marketer_admetos_session"


async def _resolve_browser_bearer(token: str, request: Request) -> AuthCtx:
    """One browser credential, under the same rules as ``require_user``.

    Admetos on: only a PAT or an ``mks_`` session; a Clerk JWT is refused so
    the consent screen cannot become a second human sign-in. Admetos off:
    a PAT or a Clerk JWT, exactly as before.
    """
    if token.startswith(tokens_repo.TOKEN_PREFIX):
        return await _resolve_pat(token, request)
    if admetos.enabled():
        if token.startswith(admetos_repo.SESSION_PREFIX):
            return await _resolve_admetos_session(token, request)
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in with Admetos")
    if token.startswith(admetos_repo.SESSION_PREFIX):
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    return await _resolve_clerk_jwt(token, request)


async def resolve_browser_session(request: Request) -> AuthCtx | None:
    """The signed-in human behind a browser navigation, or None.

    Tries the Authorization header first (so the same handler works for API
    clients and tests) and falls back to the session cookie: Clerk's
    `__session`, or the Admetos session cookie while Sign in with Admetos is
    configured (Clerk's cookie is then ignored). Returns None instead of
    raising: a page whose visitor is not signed in must send them to sign in
    and bring them back, not answer 401. A cookie that is present but invalid
    also returns None, and burns one auth-failure token so a cookie-stuffing
    loop is rate limited like any other bad credential.
    """
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header.split(" ", 1)[1]
        try:
            return await _resolve_browser_bearer(token, request)
        except HTTPException:
            return None

    if admetos.enabled():
        cookie = request.cookies.get(ADMETOS_SESSION_COOKIE, "")
        if not cookie:
            return None
        try:
            if not cookie.startswith(admetos_repo.SESSION_PREFIX):
                _consume_failure_token(request)
                return None
            return await _resolve_admetos_session(cookie, request)
        except HTTPException:
            return None

    cookie = request.cookies.get(SESSION_COOKIE, "")
    if not cookie:
        return None
    try:
        return await _resolve_clerk_jwt(cookie, request)
    except HTTPException:
        return None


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
