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
from ..admetos_members import FORMER_MEMBER, MEMBERSHIP_STALE, membership_change_applies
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

    The account is the subject's account in the token's org. A subject has
    one account per org (migration 0054): records stay in the org they were
    made in, so a sign-in through another org opens that org's own account
    and never moves this one.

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
        # Admetos never reuses an erased person's id: refuse, never refill a row.
        if await conn.fetchval(
            """select true from admetos_identities i join users u on u.id = i.user_id
                where i.issuer = $1 and i.subject = $2 and u.erased_at is not null
                limit 1""",
            issuer, ident.subject,
        ):
            raise AdmetosError("account_erased")
        user_id = await conn.fetchval(
            "select user_id from admetos_identities where issuer = $1 and subject = $2 and org_id = $3",
            issuer, ident.subject, ident.org.id,
        )
        if user_id is None:
            # An identity from before accounts were pinned that never recorded
            # an org: the org it signs in through now is the one it belongs to.
            user_id = await conn.fetchval(
                """update admetos_identities set org_id = $3
                    where issuer = $1 and subject = $2 and org_id is null
                returning user_id""",
                issuer, ident.subject, ident.org.id,
            )
        if user_id is None:
            # Linking by email is for a subject's first sign-in only. Someone
            # Marketer already knows through another org gets a new account here.
            known = await conn.fetchval(
                "select true from admetos_identities where issuer = $1 and subject = $2 limit 1",
                issuer, ident.subject,
            )
            matches: list[str] = []
            if ident.email_verified and not known:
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
                """insert into admetos_identities (issuer, subject, user_id, org_id)
                   values ($1, $2, $3, $4)""",
                issuer,
                ident.subject,
                user_id,
                ident.org.id,
            )

        # Admetos issues a token naming this org and Marketer only while
        # Marketer is installed there: a sign-in after an uninstall means it
        # is back. Nothing signs in through a deleted org.
        ended = await conn.fetchval(
            "select reason from admetos_org_ends where org_id = $1 for update", ident.org.id)
        if ended == "organization_deleted":
            raise AdmetosError("org_deleted")
        if ended == "installation_removed":
            await conn.execute("delete from admetos_org_ends where org_id = $1", ident.org.id)

        # A token older than the newest membership change Marketer applied
        # for this person in this org (a removal, a demotion) signs nothing
        # in; the transaction rolls back with it.
        if not await _admit_membership(
                conn, ident.org.id, ident.subject, ident.org.membership_version):
            raise AdmetosError(MEMBERSHIP_STALE)

        # The account's org is the one its identity is pinned to (above), so
        # this only ever records that same org again (after a removal, the
        # person is back) and refreshes its slug, name and role. The
        # users_admetos_org_pinned trigger refuses anything else. users.role
        # (platform admin) is never derived from it.
        # A token issued before Admetos removed this person from the org
        # cannot open a session in it (a sign-in racing the removal).
        if ident.issued_at is not None:
            removed = await conn.fetchval(
                """select true from admetos_member_removals
                    where org_id = $1 and subject = $2 and removed_at >= to_timestamp($3)""",
                ident.org.id, ident.subject, ident.issued_at,
            )
            if removed:
                raise AdmetosError("membership_ended")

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
                   (user_id, issuer, subject, sid, token_hash, expires_at, org_id)
               values ($1, $2, $3, $4, $5, $6, $7)""",
            user_id,
            issuer,
            ident.subject,
            ident.sid,
            _hash(token),
            expires_at,
            ident.org.id,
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
        """select s.user_id from admetos_sessions s join users u on u.id = s.user_id
            where s.token_hash = $1 and s.issuer = $2
              and s.revoked_at is null and s.expires_at > now()
              and u.erased_at is null""",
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


async def user_for_subject(issuer: str, subject: str, org_id: str) -> str | None:
    """The Marketer account an Admetos subject signed in to in this org, if
    any. An erased person is no one here."""
    pool = await get_pool()
    return await pool.fetchval(
        """select i.user_id from admetos_identities i join users u on u.id = i.user_id
            where i.issuer = $1 and i.subject = $2 and i.org_id = $3 and u.erased_at is null""",
        issuer, subject, org_id,
    )


async def users_for_org(org_id: str) -> list[str]:
    """Accounts whose recorded Admetos org is this one (at most two read:
    the caller only needs to know whether it is exactly one)."""
    pool = await get_pool()
    rows = await pool.fetch(
        "select id from users where admetos_org_id = $1 and erased_at is null limit 2", org_id)
    return [r["id"] for r in rows]


async def person_in_org(user_id: str, org_id: str, subject: str) -> bool:
    """True when the account belongs to this org: its recorded Admetos org
    (the one it last signed in through) is this one, or it has none since
    Admetos removed the person from this org (a token issued after that
    removal means Admetos let them back in; membership_ended refuses the
    earlier ones)."""
    pool = await get_pool()
    return bool(await pool.fetchval(
        """select true from users u
            where u.id = $1
              and (u.admetos_org_id = $2
                   or (u.admetos_org_id is null and exists (
                       select 1 from admetos_member_removals r
                        where r.org_id = $2 and r.subject = $3)))""",
        user_id, org_id, subject,
    ))


# ------------------------------------------------------- membership changes
#
# Admetos Accounts publishes member.removed, member.role_changed and
# person.erased (marketer.admetos_members verifies and parses them). Each is
# applied once, in one transaction with its (org, event id) record, and
# audited.

AUDIT_ACTOR = "admetos:accounts"


async def membership_ended(
    org_id: str, subject: str, issued_at: float | None, membership_version: int | None = None,
) -> bool:
    """True when Admetos removed this person from this org at or after the
    moment their token was issued, or the token predates the newest
    membership change applied for them (read only: a token never moves the
    mark)."""
    pool = await get_pool()
    mark = await pool.fetchval(
        "select version from admetos_membership_marks where org_id = $1 and subject = $2",
        org_id, subject,
    )
    if not membership_change_applies(mark, membership_version):
        return True
    if issued_at is None:
        return False
    return bool(await pool.fetchval(
        """select true from admetos_member_removals
            where org_id = $1 and subject = $2 and removed_at >= to_timestamp($3)""",
        org_id, subject, issued_at,
    ))


async def _admit_membership(conn, org_id: str, subject: str, version: int | None) -> bool:
    """Whether a membership change stamped ``version`` applies, moving the
    mark when it does. A transaction-scoped lock on the person orders two
    changes for them, even before any mark exists. Call inside the
    transaction that applies the change."""
    await conn.execute(
        "select pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"admetos-membership|{org_id}|{subject}",
    )
    mark = await conn.fetchval(
        "select version from admetos_membership_marks where org_id = $1 and subject = $2",
        org_id, subject,
    )
    if not membership_change_applies(mark, version):
        return False
    if version is not None:
        await conn.execute(
            """insert into admetos_membership_marks (org_id, subject, version)
               values ($1, $2, $3)
               on conflict (org_id, subject) do update
                   set version = excluded.version, updated_at = now()""",
            org_id, subject, version,
        )
    return True


async def _account_in_org(conn, issuer: str, subject: str, org_id: str) -> str | None:
    """The subject's account in this org (migration 0054: one per org)."""
    return await conn.fetchval(
        "select user_id from admetos_identities where issuer = $1 and subject = $2 and org_id = $3",
        issuer, subject, org_id,
    )


async def _stale(conn, action: str, org_id: str, event_id: str, detail: dict) -> dict:
    """An older membership change than one already applied: recorded, audited, ignored."""
    await _audit(conn, action, None, {**detail, "event_id": event_id, "stale": True})
    return {"user_id": None, "stale": True}


async def _claim_event(conn, org_id: str, event_id: str, event_type: str) -> bool:
    return bool(await conn.fetchval(
        """insert into admetos_inbound_events (org_id, event_id, type)
           values ($1, $2, $3) on conflict do nothing returning true""",
        org_id, event_id, event_type,
    ))


async def _audit(
    conn, action: str, user_id: str | None, metadata: dict, *,
    target_type: str = "user", actor: str = AUDIT_ACTOR,
) -> None:
    import json  # noqa: PLC0415

    await conn.execute(
        """insert into admin_audit_log (actor_id, actor_email, action, target_type, target_id, metadata)
           values ($1, '', $2, $3, $4, $5::jsonb)""",
        actor, action, target_type, user_id, json.dumps(metadata),
    )


async def apply_member_removed(
    issuer: str, *, org_id: str, subject: str, event_id: str, event_type: str,
    removed_at: datetime, detail: dict, membership_version: int | None = None,
) -> dict | None:
    """End a removed person's access through this org. None when the event
    was already applied.

    Ends the Admetos sessions they opened in this org, refuses their access
    tokens for it issued until ``removed_at``, and stops recording the org on
    their account, so its agents and its deal events no longer reach it. The
    account and everything in it stay theirs; Marketer keeps no other
    per-org access to cut."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if not await _claim_event(conn, org_id, event_id, event_type):
            return None
        # Newest first: the mark moves even when Marketer does not know the person.
        if not await _admit_membership(conn, org_id, subject, membership_version):
            return await _stale(conn, "admetos.member.removed", org_id, event_id, detail)
        await conn.execute(
            """insert into admetos_member_removals (org_id, subject, removed_at)
               values ($1, $2, $3)
               on conflict (org_id, subject) do update
                   set removed_at = greatest(admetos_member_removals.removed_at, excluded.removed_at)""",
            org_id, subject, removed_at,
        )
        user_id = await _account_in_org(conn, issuer, subject, org_id)
        sessions = 0
        unmapped = False
        if user_id is not None:
            sessions, unmapped = await _end_org_access(conn, issuer, user_id, subject, org_id)
        # A session opened through this org ends whichever account it is on.
        sessions += await _end_org_sessions(conn, issuer, subject, org_id)
        outcome = {"user_id": user_id, "sessions_ended": sessions, "org_unmapped": unmapped}
        await _audit(conn, "admetos.member.removed", user_id, {
            **detail, "event_id": event_id, "sessions_ended": sessions, "org_unmapped": unmapped,
        })
    return outcome


async def apply_member_role_changed(
    issuer: str, *, org_id: str, subject: str, event_id: str, event_type: str,
    role: str, detail: dict, membership_version: int | None = None,
) -> dict | None:
    """Record a person's new org role on the account that mirrors it. Only
    an account still mapped to this org changes; none is mapped or created.
    The org role grants nothing in Marketer (users.role, platform admin, is
    never derived from it). None when the event was already applied."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if not await _claim_event(conn, org_id, event_id, event_type):
            return None
        if not await _admit_membership(conn, org_id, subject, membership_version):
            return await _stale(conn, "admetos.member.role_changed", org_id, event_id, detail)
        user_id = await _account_in_org(conn, issuer, subject, org_id)
        changed = False
        if user_id is not None:
            changed = (await conn.execute(
                """update users set admetos_org_role = $3
                    where id = $1 and admetos_org_id = $2""",
                user_id, org_id, role,
            )).endswith(" 1")
        await _audit(conn, "admetos.member.role_changed", user_id, {
            **detail, "event_id": event_id, "applied": changed,
        })
    return {"user_id": user_id, "applied": changed}


# Columns that keep a copy of the person's email beside the account they
# acted on: (table, email column, account column). Each copy of an erased
# person's address becomes "Former member"; the row itself is a work or audit
# record and stays.
_EMAIL_COPIES: tuple[tuple[str, str, str], ...] = (
    ("admin_audit_log", "actor_email", "actor_id"),
    ("ad_actions_log", "actor_email", "user_id"),
    ("ad_approvals", "decided_by", "user_id"),
    ("revenue_audit", "actor_email", "user_id"),
    ("revenue_runs", "created_by", "user_id"),
    ("revenue_conversions", "approved_by", "user_id"),
)


def erased_email(user_id: str) -> str:
    """An unroutable address for an erased account: users.email is required,
    and nothing should ever be sent to it again."""
    return f"former-member-{user_id}@erased.invalid"


async def _end_org_access(conn, issuer: str, user_id: str, subject: str, org_id: str) -> tuple[int, bool]:
    """End the sessions opened in this org and stop recording it on the account."""
    result = await conn.execute(
        """update admetos_sessions s set revoked_at = now()
            where s.user_id = $1 and s.issuer = $2 and s.subject = $3
              and s.revoked_at is null
              and (s.org_id = $4 or (s.org_id is null and exists (
                   select 1 from users u where u.id = $1 and u.admetos_org_id = $4)))""",
        user_id, issuer, subject, org_id,
    )
    sessions = int(result.rsplit(" ", 1)[-1])
    unmapped = (await conn.execute(
        """update users set admetos_org_id = null, admetos_org_slug = null,
                            admetos_org_name = null, admetos_org_role = null
            where id = $1 and admetos_org_id = $2""",
        user_id, org_id,
    )).endswith(" 1")
    return sessions, unmapped


async def _end_org_sessions(conn, issuer: str, subject: str, org_id: str) -> int:
    """End every session the subject opened through this org, on any account."""
    result = await conn.execute(
        """update admetos_sessions set revoked_at = now()
            where issuer = $1 and subject = $2 and org_id = $3 and revoked_at is null""",
        issuer, subject, org_id,
    )
    return int(result.rsplit(" ", 1)[-1])


async def _erase_account(conn, user_id: str) -> bool:
    """Remove the copy of an erased person from one account. False when it
    was already erased."""
    row = await conn.fetchrow(
        "select email, erased_at from users where id = $1 for update", user_id)
    if row is None or row["erased_at"] is not None:
        return False
    await conn.execute("delete from admetos_sessions where user_id = $1", user_id)
    await conn.execute("delete from personal_access_tokens where user_id = $1", user_id)
    await conn.execute("delete from oauth_grants where user_id = $1", user_id)
    await conn.execute(
        "update webhook_endpoints set enabled = false where user_id = $1 and enabled",
        user_id,
    )
    email = row["email"] or ""
    if email:
        for table, column, owner in _EMAIL_COPIES:
            await conn.execute(
                f"update {table} set {column} = $3 "  # noqa: S608 (fixed names)
                f"where {owner} = $1 and lower({column}) = lower($2)",
                user_id, email, FORMER_MEMBER,
            )
    await conn.execute(
        """update users
              set email = $2, email_notifications = false, ayrshare_profile_key = null,
                  admetos_org_id = null, admetos_org_slug = null,
                  admetos_org_name = null, admetos_org_role = null,
                  role = 'user', erased_at = now()
            where id = $1""",
        user_id, erased_email(user_id),
    )
    return True


async def apply_person_erased(
    issuer: str, *, org_id: str, subject: str, event_id: str, event_type: str, detail: dict,
    membership_version: int | None = None,
) -> dict | None:
    """The person deleted their Admetos account (ADR 0020). None when the
    event was already applied.

    In the org the event names, access ends as member.removed ends it, in
    case that event has not arrived. On the first such event the copy of the
    person goes from every account they hold (one per org): every Admetos
    session, personal access token and OAuth grant (their codes and tokens
    with it) is deleted, outbound webhooks are disabled, notification email is off, the social posting
    profile key is cleared, the email becomes an unroutable address, and
    every stored copy of the address reads "Former member". ``erased_at``
    refuses any later sign-in or token for them. The Admetos link stays, ids
    only, so their other orgs' events still find the account, and the work
    in it (content, campaigns, ledgers, audit rows) is never deleted."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        # The sign-in lock, taken first as sign_in takes it: a sign-in through
        # another org either commits its account before the sweep below reads
        # the subject's accounts, or waits and then sees them erased.
        await conn.execute(
            "select pg_advisory_xact_lock(hashtextextended($1, 0))",
            f"admetos|{issuer}|{subject}",
        )
        if not await _claim_event(conn, org_id, event_id, event_type):
            return None
        # An erasure applies whatever its version; a newer one still moves the mark.
        await _admit_membership(conn, org_id, subject, membership_version)
        # Every token for this org issued until now is refused, whatever arrives later.
        await conn.execute(
            """insert into admetos_member_removals (org_id, subject, removed_at)
               values ($1, $2, now())
               on conflict (org_id, subject) do update
                   set removed_at = greatest(admetos_member_removals.removed_at, excluded.removed_at)""",
            org_id, subject,
        )
        # The subject's account in the event's org loses its access there; the
        # copy of the person goes from every account they hold (one per org).
        user_id = await _account_in_org(conn, issuer, subject, org_id)
        outcome: dict = {"user_id": user_id, "sessions_ended": 0, "org_unmapped": False,
                         "erased": False}
        if user_id is not None:
            sessions, unmapped = await _end_org_access(conn, issuer, user_id, subject, org_id)
            outcome.update(sessions_ended=sessions, org_unmapped=unmapped)
        accounts = [r["user_id"] for r in await conn.fetch(
            """select user_id from admetos_identities where issuer = $1 and subject = $2
                order by user_id""",
            issuer, subject,
        )]
        for account in accounts:
            if await _erase_account(conn, account):
                outcome["erased"] = True
        if user_id is None and accounts:
            outcome["user_id"] = user_id = accounts[0]
        await _audit(conn, "admetos.person.erased", user_id, {
            **detail, "event_id": event_id,
            **{k: v for k, v in outcome.items() if k != "user_id"},
        })
    return outcome


# ------------------------------------------------------- org and agent lifecycle
#
# marketer.admetos_lifecycle verifies and parses these: the org uninstalling
# Marketer or being deleted, an agent revoked at Accounts, and Govern
# stopping, deleting or reactivating one. Each is applied once, in one
# transaction with its (org, event id) record, and audited.

PERMANENT_BLOCKS = ("revoked", "govern_deleted")


async def org_end(org_id: str) -> str | None:
    """Why this org's Admetos tokens are refused, or None when they are not:
    ``installation_removed`` or ``organization_deleted``."""
    pool = await get_pool()
    return await pool.fetchval("select reason from admetos_org_ends where org_id = $1", org_id)


async def agent_blocked(org_id: str, agent_id: str) -> bool:
    """True when Accounts revoked this agent, or Govern stopped or deleted it, for this org."""
    pool = await get_pool()
    return bool(await pool.fetchval(
        "select true from admetos_agent_blocks where org_id = $1 and agent_id = $2",
        org_id, agent_id,
    ))


async def apply_org_ended(
    issuer: str, *, org_id: str, event_id: str, event_type: str, reason: str, detail: dict,
) -> dict | None:
    """The org uninstalled Marketer or was deleted. None when the event was
    already applied.

    Every Admetos session opened in the org ends and its tokens are refused
    (``org_end``). An uninstall keeps the accounts mapped to the org, so a
    sign-in after a reinstall picks up where it was. A deletion is never
    downgraded to an uninstall, and no account stays mapped to the org, so
    its agents and its deal events reach none. Accounts and their work stay."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if not await _claim_event(conn, org_id, event_id, event_type):
            return None
        await conn.execute(
            """insert into admetos_org_ends (org_id, reason, ended_at) values ($1, $2, now())
               on conflict (org_id) do update
                   set reason = case when admetos_org_ends.reason = 'organization_deleted'
                                     then admetos_org_ends.reason else excluded.reason end,
                       ended_at = now()""",
            org_id, reason,
        )
        result = await conn.execute(
            """update admetos_sessions s set revoked_at = now()
                where s.issuer = $1 and s.revoked_at is null
                  and (s.org_id = $2 or (s.org_id is null and exists (
                       select 1 from users u where u.id = s.user_id and u.admetos_org_id = $2)))""",
            issuer, org_id,
        )
        sessions = int(result.rsplit(" ", 1)[-1])
        unmapped = 0
        if reason == "organization_deleted":
            unmapped = int((await conn.execute(
                """update users set admetos_org_id = null, admetos_org_slug = null,
                                    admetos_org_name = null, admetos_org_role = null
                    where admetos_org_id = $1""",
                org_id,
            )).rsplit(" ", 1)[-1])
        outcome = {"sessions_ended": sessions, "accounts_unmapped": unmapped}
        await _audit(conn, f"admetos.org.{reason}", org_id, {**detail, "event_id": event_id, **outcome},
                     target_type="admetos_org")
    return outcome


async def apply_agent_change(
    *, org_id: str, event_id: str, event_type: str, kind: str, agent_id: str,
    block: str | None, at: datetime, detail: dict,
) -> dict | None:
    """Block or unblock an agent's tokens for this org. None when the event
    was already applied.

    Revoked and govern_deleted are for good. A Govern status replaces a
    Govern status only when it is newer, and ``agent_active`` lifts only a
    Govern status block older than itself, so an event arriving late cannot
    undo a newer one."""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        if not await _claim_event(conn, org_id, event_id, event_type):
            return None
        row = await conn.fetchrow(
            "select reason, at from admetos_agent_blocks where org_id = $1 and agent_id = $2 for update",
            org_id, agent_id,
        )
        applied = False
        if kind == "agent_active":
            if row is not None and row["reason"] == "govern_status" and row["at"] <= at:
                await conn.execute(
                    "delete from admetos_agent_blocks where org_id = $1 and agent_id = $2",
                    org_id, agent_id,
                )
                applied = True
        elif row is None or (row["reason"] not in PERMANENT_BLOCKS
                             and (block != "govern_status" or row["at"] <= at)):
            await conn.execute(
                """insert into admetos_agent_blocks (org_id, agent_id, reason, at)
                   values ($1, $2, $3, $4)
                   on conflict (org_id, agent_id) do update
                       set reason = excluded.reason, at = excluded.at""",
                org_id, agent_id, block, at,
            )
            applied = True
        action = "admetos.agent.unblocked" if kind == "agent_active" else "admetos.agent.blocked"
        actor = "admetos:govern" if event_type.startswith("com.admetos.govern.") else AUDIT_ACTOR
        await _audit(conn, action, agent_id, {**detail, "event_id": event_id, "applied": applied},
                     target_type="admetos_agent", actor=actor)
    return {"applied": applied}
