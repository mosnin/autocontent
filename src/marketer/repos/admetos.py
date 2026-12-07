"""Persistence for Sign in with Admetos: identities, sessions, logout replay.

Sessions are opaque bearer tokens (``mks_`` + 256 random bits) issued after a
verified sign-in. Only the sha256 is stored, so a database read leaks no
usable session, and each one is revocable at once (sign-out, back-channel
logout, a later account link).
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ..admetos import AdmetosError, Identity
from ..db import get_pool

SESSION_PREFIX = "mks_"
SESSION_TTL = timedelta(days=7)


@dataclass(frozen=True)
class SignInOutcome:
    user_id: str
    session_token: str
    expires_at: datetime
    linked: bool  # an existing account was linked on this sign-in
    created: bool  # a new account was created on this sign-in


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_user_id() -> str:
    return f"adm_{secrets.token_hex(12)}"


async def sign_in(issuer: str, ident: Identity, *, now: datetime | None = None) -> SignInOutcome:
    """Resolve (or create, or link) the user for a verified identity and open a session.

    Linking by email happens only on a subject's FIRST sign-in, only for a
    verified address, and only when exactly one account has that address.
    Linking ends every earlier session and personal access token of that
    account and disables its outbound webhooks: whoever registered the
    address before its owner arrived through Admetos keeps nothing.
    """
    now = now or datetime.now(UTC)
    token = SESSION_PREFIX + secrets.token_urlsafe(32)
    expires_at = now + SESSION_TTL
    linked = created = False

    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        # Serialize concurrent first sign-ins of one subject.
        await conn.execute(
            "select pg_advisory_xact_lock(hashtextextended($1, 0))",
            f"admetos|{issuer}|{ident.subject}",
        )
        user_id = await conn.fetchval(
            "select user_id from admetos_identities where issuer = $1 and subject = $2",
            issuer,
            ident.subject,
        )
        if user_id is None:
            matches: list[str] = []
            if ident.email_verified:
                rows = await conn.fetch(
                    "select id from users where lower(email) = $1 limit 2",
                    ident.email.lower(),
                )
                matches = [r["id"] for r in rows]
            if len(matches) == 1:
                user_id = matches[0]
                other = await conn.fetchval(
                    "select subject from admetos_identities where user_id = $1", user_id
                )
                if other is not None:
                    raise AdmetosError("account_linked_elsewhere")
                linked = True
                await conn.execute(
                    """update personal_access_tokens set revoked_at = now()
                        where user_id = $1 and revoked_at is null""",
                    user_id,
                )
                await conn.execute(
                    """update admetos_sessions set revoked_at = now()
                        where user_id = $1 and revoked_at is null""",
                    user_id,
                )
                # Outbound webhooks are a standing data feed: one registered
                # before the owner arrived would keep receiving their events.
                # Disabled, not deleted, so the owner can review and re-enable.
                await conn.execute(
                    "update webhook_endpoints set enabled = false where user_id = $1 and enabled",
                    user_id,
                )
            else:
                user_id = _new_user_id()
                created = True
                await conn.execute(
                    "insert into users (id, email) values ($1, $2)", user_id, ident.email
                )
            await conn.execute(
                "insert into admetos_identities (issuer, subject, user_id) values ($1, $2, $3)",
                issuer,
                ident.subject,
                user_id,
            )

        # Marketer has no workspaces: the token's org is recorded on the user
        # and kept current on every sign-in. users.role (platform admin) is
        # never derived from it.
        suspended = await conn.fetchval(
            """update users
                  set email = $2,
                      admetos_org_id = $3, admetos_org_slug = $4,
                      admetos_org_name = $5, admetos_org_role = $6
                where id = $1
            returning suspended_at""",
            user_id,
            ident.email,
            ident.org.id,
            ident.org.slug,
            ident.org.name,
            ident.org.role,
        )
        if suspended is not None:
            raise AdmetosError("account_suspended")

        await conn.execute(
            """insert into admetos_sessions
                   (user_id, issuer, subject, sid, token_hash, expires_at)
               values ($1, $2, $3, $4, $5, $6)""",
            user_id,
            issuer,
            ident.subject,
            ident.sid,
            _hash(token),
            expires_at,
        )
    return SignInOutcome(
        user_id=user_id, session_token=token, expires_at=expires_at, linked=linked, created=created
    )


async def resolve_session(token: str, issuer: str) -> str | None:
    """The user id of an active session, or None (unknown, revoked, expired, other issuer)."""
    if not token.startswith(SESSION_PREFIX):
        return None
    pool = await get_pool()
    return await pool.fetchval(
        """select user_id from admetos_sessions
            where token_hash = $1 and issuer = $2
              and revoked_at is null and expires_at > now()""",
        _hash(token),
        issuer,
    )


async def end_session(token: str) -> bool:
    if not token.startswith(SESSION_PREFIX):
        return False
    pool = await get_pool()
    result = await pool.execute(
        "update admetos_sessions set revoked_at = now() where token_hash = $1 and revoked_at is null",
        _hash(token),
    )
    return result.endswith(" 1")


async def consume_logout_jti(issuer: str, jti: str, acceptable_until: float) -> bool:
    """Record a logout token's jti. False when it was already seen (replay)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("delete from admetos_logout_tokens where expires_at < now()")
        inserted = await conn.fetchval(
            """insert into admetos_logout_tokens (issuer, jti, expires_at)
               values ($1, $2, to_timestamp($3))
               on conflict do nothing
               returning true""",
            issuer,
            jti,
            acceptable_until,
        )
    return bool(inserted)


async def revoke(issuer: str, *, sid: str | None, sub: str | None) -> int:
    """Back-channel logout: end the session named by ``sid`` (scoped to ``sub``
    when both are given), or every session of ``sub`` when there is no sid."""
    pool = await get_pool()
    if sid:
        result = await pool.execute(
            """update admetos_sessions set revoked_at = now()
                where issuer = $1 and sid = $2 and revoked_at is null
                  and ($3::text is null or subject = $3)""",
            issuer,
            sid,
            sub,
        )
    elif sub:
        result = await pool.execute(
            """update admetos_sessions set revoked_at = now()
                where issuer = $1 and subject = $2 and revoked_at is null""",
            issuer,
            sub,
        )
    else:
        return 0
    try:
        return int(result.rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def user_for_subject(issuer: str, subject: str) -> str | None:
    """The Marketer account an Admetos subject signed in to, if any."""
    pool = await get_pool()
    return await pool.fetchval(
        "select user_id from admetos_identities where issuer = $1 and subject = $2",
        issuer, subject,
    )


async def users_for_org(org_id: str) -> list[str]:
    """Accounts whose recorded Admetos org is this one (at most two read:
    the caller only needs to know whether it is exactly one)."""
    pool = await get_pool()
    rows = await pool.fetch("select id from users where admetos_org_id = $1 limit 2", org_id)
    return [r["id"] for r in rows]
