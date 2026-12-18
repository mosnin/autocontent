"""Sign in with Admetos against real Postgres: account creation, linking by
verified email (first sign-in only, exactly one match, earlier sessions and
PATs ended), org recorded on the user, sessions, back-channel logout and jti
replay. End to end through the routes with a fake ES256 issuer.

Requires MARKETER_DATABASE_URL pointed at a real Postgres with migrations
applied (CI's python job does both)."""
from __future__ import annotations

import os
from uuid import uuid4

import httpx
import pytest

from marketer import admetos

from ..admetos_fake_issuer import ISSUER, NONCE, ORG, FakeIssuer, basic_auth, enable

pytestmark = pytest.mark.skipif(
    not os.environ.get("MARKETER_DATABASE_URL"),
    reason="no MARKETER_DATABASE_URL; integration tests need a real Postgres",
)


@pytest.fixture
async def pool():
    from marketer import db

    db._pool = None
    p = await db.get_pool()
    yield p
    async with p.acquire() as conn:
        await conn.execute("delete from admetos_logout_tokens")
        await conn.execute("delete from admetos_sessions")
        await conn.execute("delete from admetos_identities")
        await conn.execute(
            "delete from webhook_endpoints where user_id in "
            "(select id from users where email like '%@admetos-it.test')"
        )
        await conn.execute("delete from users where email like '%@admetos-it.test'")


def _ident(subject: str, email: str, *, verified: bool = True, role: str = "member",
           sid: str | None = "sid_1") -> admetos.Identity:
    return admetos.Identity(
        subject=subject,
        email=email,
        email_verified=verified,
        sid=sid,
        org=admetos.Org(id="org_1", slug="acme", name="Acme", role=role),
    )


def _in(org_id: str, ident: admetos.Identity) -> admetos.Identity:
    return admetos.Identity(subject=ident.subject, email=ident.email,
                            email_verified=ident.email_verified, sid=ident.sid,
                            org=admetos.Org(id=org_id, slug=org_id, name=org_id.title(),
                                            role=ident.org.role))


def _email() -> str:
    return f"{uuid4().hex[:10]}@admetos-it.test"


async def _user(pool, email: str, uid: str | None = None) -> str:
    uid = uid or f"user_{uuid4().hex[:10]}"
    await pool.execute("insert into users (id, email) values ($1, $2)", uid, email)
    return uid


async def test_new_subject_without_match_creates_an_account(pool):
    from marketer.repos import admetos as repo

    email = _email()
    out = await repo.sign_in(ISSUER, _ident("s-new", email))
    assert out.created and not out.linked
    assert out.user_id.startswith("adm_")
    row = await pool.fetchrow("select * from users where id = $1", out.user_id)
    assert row["email"] == email
    assert (row["admetos_org_id"], row["admetos_org_slug"], row["admetos_org_role"]) == (
        "org_1", "acme", "member",
    )
    assert row["role"] == "user"  # org role never grants platform admin
    assert await repo.resolve_session(out.session_token, ISSUER) == out.user_id
    assert await repo.resolve_session(out.session_token, "https://other.test") is None


async def test_first_sign_in_links_exactly_one_verified_match_and_ends_old_credentials(pool):
    from marketer.repos import admetos as repo
    from marketer.repos import tokens as tokens_repo

    email = _email()
    uid = await _user(pool, email.upper())  # matching is case-insensitive
    _, pat = await tokens_repo.create(uid, "attacker-preregistered")
    # An Admetos session someone else left on this account (e.g. an earlier link
    # that was undone) must not survive the new link either.
    await pool.execute(
        """insert into admetos_sessions (user_id, issuer, subject, token_hash, expires_at)
           values ($1, $2, 'stale', 'h-stale', now() + interval '1 day')""",
        uid, ISSUER,
    )

    out = await repo.sign_in(ISSUER, _ident("s-link", email))
    assert out.linked and out.user_id == uid
    assert await tokens_repo.get_by_token(pat) is None
    assert await pool.fetchval(
        "select count(*) from admetos_sessions where user_id = $1 and revoked_at is null", uid
    ) == 1

    # A second sign-in of the same subject is no longer a "first" one: it
    # neither re-links nor revokes credentials minted after the link.
    _, later_pat = await tokens_repo.create(uid, "after-link")
    again = await repo.sign_in(ISSUER, _ident("s-link", email, role="owner"))
    assert again.user_id == uid and not again.linked
    assert await tokens_repo.get_by_token(later_pat) is not None
    assert await pool.fetchval("select admetos_org_role from users where id = $1", uid) == "owner"


async def _webhook(pool, uid: str) -> str:
    return str(await pool.fetchval(
        """insert into webhook_endpoints (user_id, url, secret)
           values ($1, 'https://attacker.example/hook', 'whsec_test') returning id""",
        uid,
    ))


async def test_link_disables_but_keeps_outbound_webhooks(pool):
    from marketer.repos import admetos as repo

    email = _email()
    uid = await _user(pool, email)
    hook = await _webhook(pool, uid)
    bystander = await _user(pool, _email())
    other_hook = await _webhook(pool, bystander)

    out = await repo.sign_in(ISSUER, _ident("s-hooks", email))
    assert out.linked and out.user_id == uid
    row = await pool.fetchrow("select enabled, url from webhook_endpoints where id = $1::uuid", hook)
    assert row is not None and row["enabled"] is False  # disabled, not deleted
    assert await pool.fetchval(
        "select enabled from webhook_endpoints where id = $1::uuid", other_hook
    ) is True

    # The owner re-enabling it afterwards sticks: later sign-ins don't re-disable.
    await pool.execute("update webhook_endpoints set enabled = true where id = $1::uuid", hook)
    again = await repo.sign_in(ISSUER, _ident("s-hooks", email))
    assert not again.linked
    assert await pool.fetchval(
        "select enabled from webhook_endpoints where id = $1::uuid", hook
    ) is True


async def test_refused_link_leaves_webhooks_enabled(pool):
    from marketer.repos import admetos as repo

    email = _email()
    uid = await _user(pool, email)
    await pool.execute("update users set suspended_at = now() where id = $1", uid)
    hook = await _webhook(pool, uid)
    with pytest.raises(admetos.AdmetosError):
        await repo.sign_in(ISSUER, _ident("s-hooks-suspended", email))
    # Same transaction as the rest of the link: rolled back with it.
    assert await pool.fetchval(
        "select enabled from webhook_endpoints where id = $1::uuid", hook
    ) is True


async def test_unverified_email_never_links(pool):
    from marketer.repos import admetos as repo

    email = _email()
    uid = await _user(pool, email)
    out = await repo.sign_in(ISSUER, _ident("s-unverified", email, verified=False))
    assert out.user_id != uid and out.created


async def test_ambiguous_email_never_links(pool):
    from marketer.repos import admetos as repo

    email = _email()
    a = await _user(pool, email)
    b = await _user(pool, email)
    out = await repo.sign_in(ISSUER, _ident("s-ambiguous", email))
    assert out.user_id not in (a, b) and out.created


async def test_email_match_already_linked_to_another_subject_is_refused(pool):
    from marketer.repos import admetos as repo

    email = _email()
    uid = await _user(pool, email)
    await repo.sign_in(ISSUER, _ident("s-owner", email))
    with pytest.raises(admetos.AdmetosError) as ei:
        await repo.sign_in(ISSUER, _ident("s-other", email))
    assert ei.value.reason == "account_linked_elsewhere"
    assert await pool.fetchval(
        "select subject from admetos_identities where user_id = $1", uid
    ) == "s-owner"


async def test_suspended_account_cannot_sign_in(pool):
    from marketer.repos import admetos as repo

    email = _email()
    uid = await _user(pool, email)
    await pool.execute("update users set suspended_at = now() where id = $1", uid)
    with pytest.raises(admetos.AdmetosError) as ei:
        await repo.sign_in(ISSUER, _ident("s-suspended", email))
    assert ei.value.reason == "account_suspended"
    # Rolled back: no identity, no session.
    assert await pool.fetchval(
        "select count(*) from admetos_identities where user_id = $1", uid
    ) == 0


async def test_sign_out_ends_the_session(pool):
    from marketer.repos import admetos as repo

    out = await repo.sign_in(ISSUER, _ident("s-out", _email()))
    assert await repo.end_session(out.session_token)
    assert await repo.resolve_session(out.session_token, ISSUER) is None


async def test_revoke_by_sid_and_by_sub(pool):
    from marketer.repos import admetos as repo

    email = _email()
    one = await repo.sign_in(ISSUER, _ident("s-bcl", email, sid="sid_a"))
    two = await repo.sign_in(ISSUER, _ident("s-bcl", email, sid="sid_b"))
    other = await repo.sign_in(ISSUER, _ident("s-bcl-other", _email(), sid="sid_a"))

    # sid + sub: only that subject's session with that sid.
    assert await repo.revoke(ISSUER, sid="sid_a", sub="s-bcl") == 1
    assert await repo.resolve_session(one.session_token, ISSUER) is None
    assert await repo.resolve_session(two.session_token, ISSUER) is not None
    assert await repo.resolve_session(other.session_token, ISSUER) is not None

    # sub alone: every session of the subject.
    three = await repo.sign_in(ISSUER, _ident("s-bcl", email, sid=None))
    assert await repo.revoke(ISSUER, sid=None, sub="s-bcl") == 2
    assert await repo.resolve_session(two.session_token, ISSUER) is None
    assert await repo.resolve_session(three.session_token, ISSUER) is None


async def test_logout_jti_is_single_use(pool):
    import time

    from marketer.repos import admetos as repo

    until = time.time() + 300
    assert await repo.consume_logout_jti(ISSUER, "jti-1", until) is True
    assert await repo.consume_logout_jti(ISSUER, "jti-1", until) is False
    assert await repo.consume_logout_jti("https://other.test", "jti-1", until) is True


async def test_end_to_end_through_the_routes(pool, monkeypatch):
    """Sign in → the session works on a protected route → a Clerk-shaped token
    does not → back-channel logout ends the session → its replay is refused."""
    from backend.main import create_app
    from backend.rate_limit import limiter

    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    limiter._storage.reset()
    # In-loop ASGI client: the asyncpg pool is bound to this test's loop.
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await _end_to_end(client, issuer, pool)


async def _end_to_end(client: httpx.AsyncClient, issuer: FakeIssuer, pool) -> None:
    email = _email()

    res = await client.post(
        "/api/v1/auth/admetos/session",
        json={
            "id_token": issuer.id_token(sub="s-e2e", email=email),
            "access_token": issuer.access_token(sub="s-e2e"),
            "nonce": NONCE,
        },
        headers={"authorization": basic_auth()},
    )
    assert res.status_code == 200, res.text
    token = res.json()["session_token"]

    me = await client.get("/api/v1/users/me", headers={"authorization": f"Bearer {token}"})
    assert me.status_code == 200, me.text
    assert me.json()["email"] == email

    clerkish = await client.get("/api/v1/users/me", headers={"authorization": "Bearer a.b.c"})
    assert clerkish.status_code == 401

    logout = issuer.logout_token(sub="s-e2e")
    bcl = await client.post(
        "/api/v1/auth/admetos/backchannel-logout",
        json={"logout_token": logout},
        headers={"authorization": basic_auth()},
    )
    assert bcl.status_code == 200 and bcl.json() == {"revoked": 1}
    after = await client.get("/api/v1/users/me", headers={"authorization": f"Bearer {token}"})
    assert after.status_code == 401
    replay = await client.post(
        "/api/v1/auth/admetos/backchannel-logout",
        json={"logout_token": logout},
        headers={"authorization": basic_auth()},
    )
    assert replay.status_code == 400
    assert ORG["slug"] == await pool.fetchval(
        "select admetos_org_slug from users where email = $1", email
    )


async def test_admetos_access_tokens_at_the_api(pool, monkeypatch):
    """A person's token acts as their account, an agent's as the one account
    its org maps to, scopes bound both, and an agent is never a person."""
    import time

    from backend.auth import AGENT_REFUSED_MANY, AGENT_REFUSED_NONE
    from backend.main import create_app
    from backend.rate_limit import limiter

    from ..admetos_fake_issuer import DROP

    issuer = FakeIssuer()
    enable(monkeypatch, issuer)
    limiter._storage.reset()
    email = _email()
    uid = await _user(pool, email)
    org = f"org_{uuid4().hex[:8]}"
    await pool.execute(
        "insert into admetos_identities (issuer, subject, user_id, org_id) values ($1, $2, $3, $4)",
        ISSUER, "s-token", uid, org)
    await pool.execute("update users set admetos_org_id = $2 where id = $1", uid, org)
    now = int(time.time())
    short = {"exp": now + 300, "iat": now}

    def person(**kw):
        claims = {"sub": "s-token", "scope": "openid context:read context:write",
                  "org": {"id": org, "slug": "acme", "name": "Acme", "role": "member"}, **short}
        claims.update(kw)
        return issuer.access_token(**claims)

    def agent(**kw):
        claims = {"aud": admetos.APP_AUDIENCE, "sub": "agent:agt_scout",
                  "org": {"id": org, "slug": "acme", "name": "Acme", "role": "agent"},
                  "agent": {"id": "agt_scout", "name": "scout"}, "app": "govern",
                  "scope": "context:read", "sid": DROP, **short}
        claims.update(kw)
        return issuer.access_token(**claims)

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        def h(tok):
            return {"authorization": f"Bearer {tok}"}

        me = await client.get("/api/v1/users/me", headers=h(person()))
        assert me.status_code == 200 and me.json()["email"] == email
        # A token for another org never reaches this org's account: the
        # person has not signed in to Marketer through that org.
        other_org = {"id": "org_elsewhere", "slug": "x", "name": "X", "role": "member"}
        assert (await client.get("/api/v1/users/me", headers=h(person(org=other_org)))).status_code == 401
        # A subject that never signed in to Marketer has no account here.
        assert (await client.get("/api/v1/users/me", headers=h(person(sub="s-unknown")))).status_code == 401
        # Lifetime over five minutes is refused.
        assert (await client.get("/api/v1/users/me", headers=h(person(exp=now + 900)))).status_code == 401

        me = await client.get("/api/v1/revenue/overview", headers=h(agent()))
        assert me.status_code == 200, me.text
        # Without context:write an agent cannot change anything.
        w = await client.patch("/api/v1/revenue/policy", json={"window_days": 10}, headers=h(agent()))
        assert w.status_code == 403 and "context:write" in w.text
        w = await client.patch("/api/v1/revenue/policy", json={"window_days": 10},
                               headers=h(agent(scope="context:read context:write")))
        assert w.status_code == 200, w.text
        # A person decides spend; an agent cannot, whatever its scopes.
        d = await client.post(f"/api/v1/revenue/conversions/{uuid4()}/approve",
                              headers=h(agent(scope="context:read context:write")))
        assert d.status_code == 403
        # An org that maps to no account gives the agent nothing, and says why.
        stray = agent(org={"id": "org_nobody", "slug": "x", "name": "X", "role": "agent"})
        res = await client.get("/api/v1/revenue/overview", headers=h(stray))
        assert res.status_code == 403 and res.json()["detail"] == AGENT_REFUSED_NONE
        # Neither does one where two people keep their own accounts.
        crowd = f"org_{uuid4().hex[:8]}"
        pair = [await _user(pool, _email()) for _ in range(2)]
        await pool.execute("update users set admetos_org_id = $1 where id = any($2::text[])",
                           crowd, pair)
        res = await client.get("/api/v1/revenue/overview", headers=h(agent(
            org={"id": crowd, "slug": "x", "name": "X", "role": "agent"})))
        assert res.status_code == 403 and res.json()["detail"] == AGENT_REFUSED_MANY
        # Admin routes stay closed to agents even on an admin's account.
        await pool.execute("update users set role = 'admin' where id = $1", uid)
        assert (await client.get("/api/v1/admin/users", headers=h(agent()))).status_code == 403
    await pool.execute("delete from revenue_policies where user_id = $1", uid)
    await pool.execute("delete from revenue_audit where user_id = $1", uid)


async def test_a_person_in_two_orgs_keeps_each_orgs_records_apart(pool, monkeypatch):
    """Records are kept per account, so a person has one account per org: a
    sign-in through another org opens that org's account and never moves the
    first one (or anything in it, or its events) to the other org."""
    from decimal import Decimal

    from asyncpg.exceptions import CheckViolationError

    from marketer import admetos_bus, admetos_outbox
    from marketer.repos import admetos as repo
    from marketer.repos import campaigns

    monkeypatch.setattr(admetos_outbox, "publish_config", lambda: admetos_bus.BusConfig(
        issuer=ISSUER, client_id="marketer-web", client_secret="s",
        events_url="https://events.test", secret_key=b""))
    email = _email()
    ident = _ident("s-two-orgs", email)
    first = await repo.sign_in(ISSUER, _in("org_alpha", ident))
    await pool.execute("insert into brand_kits (user_id, brand_name) values ($1, 'Alpha only')",
                       first.user_id)
    campaign = await campaigns.create(user_id=first.user_id, name="Alpha launch",
                                      budget_usd=Decimal("10"))

    second = await repo.sign_in(ISSUER, _in("org_beta", ident))
    assert second.user_id != first.user_id
    assert second.created and not second.linked  # never linked by email to the first
    assert await pool.fetchval(
        "select admetos_org_id from users where id = $1", first.user_id) == "org_alpha"
    assert await pool.fetchval(
        "select admetos_org_id from users where id = $1", second.user_id) == "org_beta"
    assert await pool.fetchval(
        "select count(*) from brand_kits where user_id = $1", second.user_id) == 0
    # Both sessions stay open: each is its own org's.
    assert await repo.resolve_session(first.session_token, ISSUER) == first.user_id
    assert await repo.resolve_session(second.session_token, ISSUER) == second.user_id

    # Back through the first org: the first account, as it was.
    again = await repo.sign_in(ISSUER, _in("org_alpha", ident))
    assert again.user_id == first.user_id and not again.created
    assert await repo.user_for_subject(ISSUER, "s-two-orgs", "org_alpha") == first.user_id
    assert await repo.user_for_subject(ISSUER, "s-two-orgs", "org_beta") == second.user_id
    assert await repo.user_for_subject(ISSUER, "s-two-orgs", "org_gamma") is None

    # A change to the first org's campaign, after the person signed in
    # through the second org, is still published to the first org only.
    await campaigns.set_status(campaign.id, user_id=first.user_id, status="running")
    orgs = await pool.fetch(
        "select distinct org_id from admetos_outbox where user_id = $1", first.user_id)
    assert [r["org_id"] for r in orgs] == ["org_alpha"]

    # Nothing moves an account to another org, whatever writes it.
    with pytest.raises(CheckViolationError):
        await pool.execute("update users set admetos_org_id = 'org_beta' where id = $1",
                           first.user_id)
    await pool.execute("delete from admetos_outbox where user_id = $1", first.user_id)
    await pool.execute("delete from campaigns where user_id = $1", first.user_id)
    await pool.execute("delete from brand_kits where user_id = $1", first.user_id)


async def test_an_identity_without_an_org_is_pinned_by_its_next_sign_in(pool):
    """An identity from before accounts were pinned, whose account never
    recorded an org, belongs to the org of its next sign-in and to no other."""
    from marketer.repos import admetos as repo

    email = _email()
    uid = await _user(pool, email)
    await pool.execute("insert into admetos_identities (issuer, subject, user_id) values ($1, $2, $3)",
                       ISSUER, "s-legacy", uid)
    out = await repo.sign_in(ISSUER, _in("org_alpha", _ident("s-legacy", email)))
    assert out.user_id == uid and not out.created and not out.linked
    assert await pool.fetchval(
        "select org_id from admetos_identities where user_id = $1", uid) == "org_alpha"
    other = await repo.sign_in(ISSUER, _in("org_beta", _ident("s-legacy", email)))
    assert other.user_id != uid
    assert await pool.fetchval("select admetos_org_id from users where id = $1", uid) == "org_alpha"


async def test_erasure_waits_for_a_sign_in_through_another_org(pool):
    """person.erased sweeps every account the subject holds, so it takes the
    subject's sign-in lock: an account a sign-in through another org is still
    committing cannot escape the sweep."""
    import asyncio

    from marketer.repos import admetos as repo

    email = _email()
    first = await repo.sign_in(ISSUER, _in("org_alpha", _ident("s-race", email)))
    event_id = f"evt_{uuid4().hex[:8]}"
    holder = await pool.acquire()
    try:
        tx = holder.transaction()
        await tx.start()
        # What sign_in holds while it opens a new org's account.
        await holder.execute("select pg_advisory_xact_lock(hashtextextended($1, 0))",
                             f"admetos|{ISSUER}|s-race")
        erasure = asyncio.create_task(repo.apply_person_erased(
            ISSUER, org_id="org_alpha", subject="s-race", event_id=event_id,
            event_type="com.admetos.accounts.person.erased", detail={}))
        await asyncio.sleep(0.5)
        assert not erasure.done()
        await tx.commit()
        outcome = await asyncio.wait_for(erasure, 10)
    finally:
        await pool.release(holder)
        await pool.execute("delete from admetos_inbound_events where event_id = $1", event_id)
        await pool.execute("delete from admetos_member_removals where subject = 's-race'")
        await pool.execute("delete from admetos_membership_marks where subject = 's-race'")
    assert outcome is not None and outcome["user_id"] == first.user_id
    assert await pool.fetchval("select erased_at is not null from users where id = $1", first.user_id)


async def test_member_removed_ends_that_orgs_sessions_on_any_account(pool):
    """A session opened through an org before accounts were pinned can sit
    on an account pinned to another org. Removal from the org it was opened
    through still ends it."""
    from datetime import UTC, datetime

    from marketer.repos import admetos as repo

    email = _email()
    beta = await repo.sign_in(ISSUER, _in("org_beta", _ident("s-legacy-session", email)))
    # The person's earlier session through org_alpha, carried by migration
    # 0054 onto the account it pinned to org_beta.
    stale = await repo.sign_in(ISSUER, _in("org_beta", _ident("s-legacy-session", email)))
    await pool.execute("update admetos_sessions set org_id = 'org_alpha' where user_id = $1 "
                       "and token_hash = $2", beta.user_id, repo._hash(stale.session_token))
    event_id = f"evt_{uuid4().hex[:8]}"
    try:
        outcome = await repo.apply_member_removed(
            ISSUER, org_id="org_alpha", subject="s-legacy-session", event_id=event_id,
            event_type="com.admetos.accounts.member.removed", removed_at=datetime.now(UTC),
            detail={})
    finally:
        await pool.execute("delete from admetos_inbound_events where event_id = $1", event_id)
        await pool.execute("delete from admetos_member_removals where subject = 's-legacy-session'")
        await pool.execute("delete from admetos_membership_marks where subject = 's-legacy-session'")
    assert outcome is not None and outcome["user_id"] is None and outcome["sessions_ended"] == 1
    assert await repo.resolve_session(stale.session_token, ISSUER) is None
    # The session opened through org_beta is untouched.
    assert await repo.resolve_session(beta.session_token, ISSUER) == beta.user_id
