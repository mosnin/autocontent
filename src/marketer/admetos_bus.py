"""The Admetos event bus, the consuming side: Marketer's own subscriptions.

The bus delivers only to subscriptions an app created through its API
(``POST /v1/subscriptions``, scope ``events:subscribe``), one org at a time,
with a machine token (client credentials, ``resource=urn:admetos:events``).
The signing secret comes back once, on creation; Marketer keeps it sealed
(AES-256-GCM under ``ADMETOS_WEBHOOK_SECRET_KEY``, additional data
``<org>/<subscription>``) and opens it only to verify a delivery.

``ensure_subscriptions`` is idempotent: it keeps a subscription whose secret
it holds and whose endpoint is current, deletes any it cannot verify (secret
lost, endpoint moved, duplicates), and creates what is missing. It runs
after a sign-in records an org, from the daily cron, and from
``marketer admetos ensure-subscriptions``.

Deliveries are signed ``admetos-signature: t=<unix>,v1=<hex>`` where v1 is
HMAC-SHA256(secret, t + "." + body); older than five minutes is refused
(Admetos platform docs/specs/events.md).

Off unless ADMETOS_ISSUER, ADMETOS_CLIENT_ID, ADMETOS_CLIENT_SECRET,
ADMETOS_EVENTS_URL and ADMETOS_WEBHOOK_SECRET_KEY are all set.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import admetos
from .config import settings

log = logging.getLogger(__name__)

EVENTS_AUDIENCE = "urn:admetos:events"
WEBHOOK_SIGNATURE_HEADER = "admetos-signature"
SIGNATURE_TOLERANCE_SECONDS = 300
TIMEOUT_S = 10.0
TOKEN_REFRESH_MARGIN_S = 30
WEBHOOK_PATH = "/api/v1/revenue/sources/scalar/events"
ACCOUNTS_WEBHOOK_PATH = "/api/v1/admetos/events"

# What Revenue consumes. Closures, value corrections and reopenings
# (Scalar src/lib/admetos/objects.ts SCALAR_EVENT_TYPES).
CONSUMED_EVENT_TYPES: tuple[str, ...] = (
    "com.admetos.scalar.deal.won",
    "com.admetos.scalar.deal.lost",
    "com.admetos.scalar.deal.corrected",
    "com.admetos.scalar.deal.reopened",
)

OPPORTUNITY_TYPES = (
    "com.admetos.scalar.response.attributed",
    "com.admetos.scalar.opportunity.reviewed",
)

# Accounts membership changes (Admetos contracts ACCOUNTS_EVENT_TYPES):
# member.removed and member.role_changed, one wildcard subscription.
ACCOUNTS_MEMBER_FILTER = "com.admetos.accounts.member.*"
ACCOUNTS_MEMBER_TYPES: tuple[str, ...] = (
    "com.admetos.accounts.member.removed",
    "com.admetos.accounts.member.role_changed",
)

# Accounts person events (ADR 0020): person.erased, published in every org
# the person was in once they delete their Admetos account.
ACCOUNTS_PERSON_FILTER = "com.admetos.accounts.person.*"
ACCOUNTS_PERSON_TYPES: tuple[str, ...] = (
    "com.admetos.accounts.person.erased",
)

# The org and agent lifecycle (marketer.admetos_lifecycle), one exact-type
# subscription each: Accounts' uninstall, org deletion and agent revocation,
# and Govern's own agent events. No wildcard covers them.
LIFECYCLE_TYPES: tuple[str, ...] = (
    "com.admetos.accounts.installation.removed",
    "com.admetos.accounts.organization.deleted",
    "com.admetos.accounts.agent.revoked",
    "com.admetos.govern.agent.status_changed",
    "com.admetos.govern.agent.deleted",
)

# Every subscription Marketer keeps per org: filter, then the path the bus
# delivers it to. The manifest's events.subscribes must declare exactly these.
SUBSCRIPTIONS: tuple[tuple[str, str], ...] = (
    *((t, WEBHOOK_PATH) for t in (*CONSUMED_EVENT_TYPES, *OPPORTUNITY_TYPES)),
    (ACCOUNTS_MEMBER_FILTER, ACCOUNTS_WEBHOOK_PATH),
    (ACCOUNTS_PERSON_FILTER, ACCOUNTS_WEBHOOK_PATH),
    *((t, ACCOUNTS_WEBHOOK_PATH) for t in LIFECYCLE_TYPES),
)


class BusError(Exception):
    """A refusal or an outage, with a short reason that is safe to log."""


# ------------------------------------------------------------------ config


@dataclass(frozen=True)
class BusConfig:
    issuer: str
    client_id: str
    client_secret: str
    events_url: str
    secret_key: bytes


def _usable(url: str) -> bool:
    if url.startswith("https://"):
        return True
    return url.startswith(("http://localhost", "http://127.0.0.1"))


def bus_config() -> BusConfig | None:
    cfg = admetos.config()
    events_url = settings.admetos_events_url.strip().rstrip("/")
    raw_key = settings.admetos_webhook_secret_key.strip()
    if cfg is None or not events_url or not raw_key or not _usable(events_url):
        return None
    try:
        key = base64.b64decode(raw_key, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(key) != 32:
        return None
    return BusConfig(
        issuer=cfg.issuer, client_id=cfg.client_id, client_secret=cfg.client_secret,
        events_url=events_url, secret_key=key,
    )


def webhook_endpoint() -> str:
    """Where the bus delivers Scalar deals: ADMETOS_EVENTS_WEBHOOK_URL, else
    the API origin."""
    override = settings.admetos_events_webhook_url.strip()
    if override:
        return override
    return f"{webhook_origin()}{WEBHOOK_PATH}"


def webhook_origin() -> str:
    """The origin the bus delivers to: the origin of
    ADMETOS_EVENTS_WEBHOOK_URL when set, else the app URL."""
    override = settings.admetos_events_webhook_url.strip()
    if override:
        parts = urlsplit(override)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
    return (settings.app_url or "https://www.marketer.sh").rstrip("/")


def subscription_endpoints(origin: str | None = None) -> dict[str, str]:
    """Each subscribed filter and the URL the bus should deliver it to."""
    base = (origin or webhook_origin()).rstrip("/")
    out = {filt: f"{base}{path}" for filt, path in SUBSCRIPTIONS}
    if origin is None and settings.admetos_events_webhook_url.strip():
        for filt in (*CONSUMED_EVENT_TYPES, *OPPORTUNITY_TYPES):
            out[filt] = webhook_endpoint()
    return out


# ------------------------------------------------------------------ tracing


_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")

# The trace a request from Admetos carried in (see continue_trace), for when
# OpenTelemetry is off and so has no span to continue it.
_inbound_trace: ContextVar[str | None] = ContextVar("admetos_inbound_trace", default=None)


def trace_id_of(value: str | None) -> str | None:
    """The trace id a valid traceparent names (version 00, non-zero ids)."""
    m = _TRACEPARENT.match((value or "").strip().lower())
    if not m or not m.group(1).strip("0") or not m.group(2).strip("0"):
        return None
    return m.group(1)


def continue_trace(header: str | None) -> str:
    """Join the trace a request from Admetos (a bus delivery, back-channel
    logout, a sign-in) carries in its traceparent, so the calls Marketer makes
    back to Admetos while handling it are spans of the same trace. A request
    without one starts a trace. Returns the trace id, for log lines."""
    trace_id = trace_id_of(header) or os.urandom(16).hex()
    _inbound_trace.set(trace_id)
    return trace_id


def _otel_trace_id() -> str | None:
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            return f"{ctx.trace_id:032x}"
    except Exception:  # noqa: BLE001 - tracing must never break a call
        return None
    return None


def current_trace_id() -> str | None:
    """The trace the current work belongs to: the recording OpenTelemetry
    span, else the one a request from Admetos carried in."""
    return _otel_trace_id() or _inbound_trace.get()


def traceparent() -> str:
    """W3C trace context for an outbound call to Admetos: a new span of the
    current trace (current_trace_id), otherwise a new trace."""
    return f"00-{current_trace_id() or os.urandom(16).hex()}-{os.urandom(8).hex()}-01"


def trace_headers() -> dict[str, str]:
    return {"traceparent": traceparent()}


# --------------------------------------------------------------- secrets


def secret_aad(org_id: str, subscription_id: str) -> str:
    return f"{org_id}/{subscription_id}"


def seal_secret(key: bytes, plaintext: str, aad: str) -> str:
    """``v1:`` + base64(12-byte IV, ciphertext, 16-byte tag): the bus's and
    Scalar's format, so the rule is the same everywhere in the suite."""
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, plaintext.encode(), aad.encode())
    return "v1:" + base64.b64encode(iv + ct).decode()


def open_secret(key: bytes, sealed: str, aad: str) -> str | None:
    """None when the value is not ours (wrong key, wrong row, tampered)."""
    if not sealed.startswith("v1:"):
        return None
    try:
        raw = base64.b64decode(sealed[3:], validate=True)
        if len(raw) < 12 + 16 + 1:
            return None
        return AESGCM(key).decrypt(raw[:12], raw[12:], aad.encode()).decode()
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------- signatures


def sign_webhook(secret: str, body: bytes, now: int | None = None) -> str:
    """How the bus signs a delivery. Used by tests and local tooling."""
    t = int(time.time()) if now is None else now
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def check_signature(
    secrets: list[str], body: bytes, header: str | None, *, now: float | None = None
) -> str:
    """"ok", "missing", "malformed", "stale" or "bad". Any secret may match
    (an org can hold one subscription per event type)."""
    if not header:
        return "missing"
    parts: dict[str, str] = {}
    for piece in header.split(","):
        k, sep, v = piece.strip().partition("=")
        if sep and k not in parts:
            parts[k] = v.strip()
    v1 = parts.get("v1", "")
    try:
        t = int(parts.get("t", ""))
    except ValueError:
        return "malformed"
    if len(v1) != 64 or any(c not in "0123456789abcdef" for c in v1):
        return "malformed"
    if abs((time.time() if now is None else now) - t) > SIGNATURE_TOLERANCE_SECONDS:
        return "stale"
    signed = f"{t}.".encode() + body
    for secret in secrets:
        expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, v1):
            return "ok"
    return "bad"


# ---------------------------------------------------------- machine tokens

Send = Callable[..., Awaitable[httpx.Response]]


async def _default_send(method: str, url: str, **kw: Any) -> httpx.Response:
    async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
        return await client.request(method, url, **kw)


async def _admetos_call(send: Send, method: str, url: str, **kw: Any) -> httpx.Response:
    """Every call to Admetos: a traceparent (a new span of the current trace)
    and one log line naming the call, its trace and its answer, so a failure
    here can be found on the Admetos side."""
    tp = traceparent()
    kw["headers"] = {**(kw.get("headers") or {}), "traceparent": tp}
    line = f"admetos: {method} {urlsplit(url).path} trace={trace_id_of(tp)}"
    try:
        res = await send(method, url, **kw)
    except httpx.HTTPError as e:
        log.warning("%s -> %s", line, type(e).__name__)
        raise
    log.info("%s -> %s", line, res.status_code)
    return res


_tokens: dict[str, tuple[str, float]] = {}


def reset_token_cache() -> None:
    _tokens.clear()


def evict_token(
    cfg: BusConfig, org_id: str, scope: str, resource: str = EVENTS_AUDIENCE
) -> None:
    """Forget a cached token the bus refused (a 401), so the next attempt mints one."""
    _tokens.pop(f"{cfg.issuer}|{cfg.client_id}|{org_id}|{resource}|{scope}", None)


async def machine_token(
    cfg: BusConfig, org_id: str, scope: str, send: Send | None = None,
    resource: str = EVENTS_AUDIENCE,
) -> str:
    """A machine token for one org's installation of Marketer, for the bus
    (the default) or another shared audience such as research. Cached until
    30 seconds before it expires (they live five minutes)."""
    key = f"{cfg.issuer}|{cfg.client_id}|{org_id}|{resource}|{scope}"
    hit = _tokens.get(key)
    if hit and time.time() < hit[1] - TOKEN_REFRESH_MARGIN_S:
        return hit[0]
    send = send or _default_send
    basic = base64.b64encode(
        f"{quote(cfg.client_id, safe='')}:{quote(cfg.client_secret, safe='')}".encode()
    ).decode()
    try:
        res = await _admetos_call(
            send, "POST", f"{cfg.issuer}/oauth2/token",
            headers={"authorization": f"Basic {basic}", "accept": "application/json"},
            data={"grant_type": "client_credentials", "org": org_id,
                  "resource": resource, "scope": scope},
        )
    except httpx.HTTPError as e:
        raise BusError(f"token endpoint unreachable: {type(e).__name__}") from e
    body = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
    token = body.get("access_token") if isinstance(body, dict) else None
    if res.status_code != 200 or not isinstance(token, str) or not token:
        code = body.get("error") if isinstance(body, dict) else None
        raise BusError(f"installation refused: {code or f'http_{res.status_code}'}")
    ttl = body.get("expires_in")
    ttl = float(ttl) if isinstance(ttl, (int, float)) and ttl > 0 else 300.0
    _tokens[key] = (token, time.time() + ttl)
    return token


# ----------------------------------------------------------- subscriptions


@dataclass
class EnsureResult:
    ok: bool
    reason: str = ""
    kept: list[str] | None = None
    created: list[str] | None = None
    removed: list[str] | None = None


async def held_secrets(
    org_id: str, cfg: BusConfig, filters: tuple[str, ...] | None = None
) -> list[str]:
    """The signing secrets this org's subscriptions hold, opened. With
    ``filters``, only those subscriptions' secrets: a delivery verifies only
    against the subscription that carries its kind of event."""
    from .db import get_pool

    pool = await get_pool()
    rows = await pool.fetch(
        """select subscription_id, sealed_secret from admetos_subscriptions
            where org_id = $1 and ($2::text[] is null or filter = any($2::text[]))""",
        org_id, list(filters) if filters is not None else None,
    )
    out = []
    for r in rows:
        s = open_secret(cfg.secret_key, r["sealed_secret"], secret_aad(org_id, r["subscription_id"]))
        if s is not None:
            out.append(s)
    return out


async def ensure_subscriptions(
    org_id: str, *, cfg: BusConfig | None = None, send: Send | None = None,
    origin: str | None = None,
) -> EnsureResult:
    """Make the bus deliver every filter in SUBSCRIPTIONS for this org to
    Marketer, once each, with a secret Marketer holds. Never raises."""
    from .db import get_pool

    cfg = cfg or bus_config()
    if cfg is None:
        return EnsureResult(ok=False, reason="bus not configured")
    send = send or _default_send
    endpoints = subscription_endpoints(origin)
    try:
        token = await machine_token(cfg, org_id, "events:subscribe", send)
        auth = {"authorization": f"Bearer {token}", "accept": "application/json"}

        async def call(method: str, path: str, json: Any = None) -> httpx.Response:
            return await _admetos_call(send, method, f"{cfg.events_url}{path}", headers=auth, json=json)

        listed = await call("GET", "/v1/subscriptions")
        if listed.status_code != 200:
            return EnsureResult(ok=False, reason=f"list: HTTP {listed.status_code}")
        remote = [
            s for s in (listed.json().get("subscriptions") or [])
            if isinstance(s, dict) and s.get("filter") in endpoints
        ]
        pool = await get_pool()
        held = {r["subscription_id"] for r in await pool.fetch(
            "select subscription_id from admetos_subscriptions where org_id = $1", org_id)}
        kept: list[str] = []
        created: list[str] = []
        removed: list[str] = []
        for filt, endpoint in endpoints.items():
            have = False
            for sub in (s for s in remote if s["filter"] == filt):
                sid = str(sub.get("id", ""))
                if (not have and sid in held and sub.get("endpoint") == endpoint
                        and sub.get("status", "active") == "active"):
                    have = True
                    kept.append(sid)
                    continue
                # One whose secret Marketer does not hold delivers events it
                # can only refuse; a duplicate delivers everything twice; a
                # disabled one delivers nothing.
                d = await call("DELETE", f"/v1/subscriptions/{quote(sid, safe='')}")
                if d.status_code < 300 or d.status_code == 404:
                    removed.append(sid)
                    await pool.execute(
                        "delete from admetos_subscriptions where org_id = $1 and subscription_id = $2",
                        org_id, sid)
            if have:
                continue
            res = await call("POST", "/v1/subscriptions", {"filter": filt, "endpoint": endpoint})
            if res.status_code not in (200, 201):
                return EnsureResult(ok=False, reason=f"create {filt}: HTTP {res.status_code}")
            made = res.json()
            sid, secret = made.get("id"), made.get("secret")
            if not isinstance(sid, str) or not isinstance(secret, str) or not sid or not secret:
                return EnsureResult(ok=False, reason=f"create {filt}: no id or secret")
            await pool.execute(
                """insert into admetos_subscriptions
                       (org_id, subscription_id, filter, endpoint, sealed_secret)
                   values ($1, $2, $3, $4, $5)
                   on conflict (org_id, subscription_id) do update
                       set sealed_secret = excluded.sealed_secret, endpoint = excluded.endpoint""",
                org_id, sid, filt, endpoint,
                seal_secret(cfg.secret_key, secret, secret_aad(org_id, sid)),
            )
            created.append(sid)
        live = set(kept) | set(created)
        for sid in held - live - set(removed):
            await pool.execute(
                "delete from admetos_subscriptions where org_id = $1 and subscription_id = $2",
                org_id, sid)
            removed.append(sid)
        return EnsureResult(ok=True, kept=kept, created=created, removed=removed)
    except BusError as e:
        return EnsureResult(ok=False, reason=str(e))
    except Exception as e:  # noqa: BLE001 - background work never raises
        log.warning("admetos.bus: ensure_subscriptions for %s failed trace=%s: %s",
                    org_id, current_trace_id(), type(e).__name__)
        return EnsureResult(ok=False, reason=type(e).__name__)


async def mapped_orgs() -> list[str]:
    """Every org a Marketer account is mapped to. An org shared by two
    accounts is included: Revenue ignores its deals, but its membership
    changes still have to reach both accounts."""
    from .db import get_pool

    pool = await get_pool()
    rows = await pool.fetch(
        """select distinct admetos_org_id from users where admetos_org_id is not null
            order by admetos_org_id""")
    return [r["admetos_org_id"] for r in rows]


async def ensure_all() -> dict[str, str]:
    out: dict[str, str] = {}
    for org in await mapped_orgs():
        r = await ensure_subscriptions(org)
        out[org] = "ok" if r.ok else r.reason
    return out
