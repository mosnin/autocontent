"""Marketer's own events on the Admetos bus (Admetos ADR 0060).

Marketer publishes four kinds of change, as CloudEvents in the envelope every
product sends (``source`` adm://marketer, ``subject`` the record's URN,
``data.object`` its card, ``data.links`` what it relates to):

  com.admetos.marketer.campaign.created   a campaign was made
  com.admetos.marketer.campaign.updated   its status moved (draft, running,
                                          paused, completed)
  com.admetos.marketer.asset.published    an article went live, a video was
                                          posted (Ayrshare confirmed it), or a
                                          Studio asset was first linked to a
                                          posted video

Every event row is written to ``admetos_outbox`` in the same transaction as
the change (``queue_*`` take the caller's connection), so a crash cannot
commit the change without its event. The minute cron drains the outbox
(``drain``): each row is claimed under a lease with a compare-and-set, so two
drains never send it at once; the bus's answer is read with the contract's
``publish_verdict``; outages wait out ``retry_delay_s``; a refusal, or a row
still failing after eight attempts, is a dead letter, kept 30 days and listed
and put back by an operator (``scripts/admetos_outbox.py dead-letters`` and
``redrive``).

The delivery rules are copied from the Admetos contracts (``delivery.ts``) and
the outbox follows Scalar's (src/lib/admetos/outbox.ts) and Operate's
(convex/_admetosOutbox.ts); tests/test_admetos_outbox.py pins the copy.

Cards carry ids and titles only: never an article's body, a script, a
caption, a budget or anything a person typed beyond a name. Nothing is
queued unless the bus is configured (``publish_config``) and the account is
mapped to an Admetos org.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx

from . import admetos, admetos_bus
from .config import settings

log = logging.getLogger(__name__)

APP_ID = "marketer"
SOURCE = f"adm://{APP_ID}"
ORIGIN = "https://www.marketer.sh"

# --------------------------------------------------------------- objects

# The manifest's `objects`, field for field (tests/test_admetos_manifest.py).
# Each URL is a page the app already serves for that record.
OBJECTS: tuple[dict[str, str], ...] = (
    {"kind": "campaign", "is": "work", "url": f"{ORIGIN}/campaigns/{{id}}",
     "description": "A marketing push: video, articles and ads run together over a window and a budget."},
    {"kind": "ad_campaign", "is": "work", "url": f"{ORIGIN}/ads/campaigns/{{id}}",
     "description": "A paid campaign on an ad platform, governed by its spend guard."},
    {"kind": "article", "is": "document", "url": f"{ORIGIN}/articles/{{id}}",
     "description": "An SEO article, from draft to published."},
    {"kind": "video", "is": "file", "url": f"{ORIGIN}/queue/{{id}}",
     "description": "A short-form video, from script to posted."},
    {"kind": "asset", "is": "file", "url": f"{ORIGIN}/campaigns/assets/{{id}}",
     "description": "An image, video, voice or piece of copy made in the Studio, with its prompt, model and cost."},
)

EventName = Literal["campaign.created", "campaign.updated", "asset.published"]

EVENT_TYPES: dict[str, str] = {
    "campaign.created": f"com.admetos.{APP_ID}.campaign.created",
    "campaign.updated": f"com.admetos.{APP_ID}.campaign.updated",
    "asset.published": f"com.admetos.{APP_ID}.asset.published",
}

# The manifest's `events.publishes`, field for field.
PUBLISHES: tuple[dict[str, str], ...] = (
    {"type": EVENT_TYPES["campaign.created"], "description": "A campaign was made."},
    {"type": EVENT_TYPES["campaign.updated"], "description": "A campaign started, paused, resumed or completed."},
    {"type": EVENT_TYPES["asset.published"], "description": "An article went live, a video was posted, or a Studio asset was used in a posted video."},
)


def urn(kind: str, record_id: str | UUID) -> str:
    return f"urn:admetos:{APP_ID}:{kind}:{record_id}"


def _clip(s: str, n: int = 200) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


CAMPAIGN_STATE = {"draft": "open", "running": "active", "paused": "open", "completed": "done"}


def campaign_data(name: str, status: str) -> dict[str, Any]:
    return {"object": {"is": "work", "title": _clip(name or "Untitled campaign"),
                       "state": CAMPAIGN_STATE.get(status, "open")}}


def _part_of(campaign_id: UUID | str | None, campaign_name: str | None) -> list[dict[str, str]]:
    if not campaign_id:
        return []
    link = {"rel": "part_of", "urn": urn("campaign", campaign_id), "is": "work"}
    if campaign_name:
        link["title"] = _clip(campaign_name)
    return [link]


def article_data(title: str, campaign_id: Any = None, campaign_name: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"object": {"is": "document", "title": _clip(title or "Untitled article")}}
    links = _part_of(campaign_id, campaign_name)
    if links:
        out["links"] = links
    return out


def video_data(title: str, campaign_id: Any = None, campaign_name: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"object": {"is": "file", "title": _clip(title or "Video"), "mediaType": "video/mp4"}}
    links = _part_of(campaign_id, campaign_name)
    if links:
        out["links"] = links
    return out


STUDIO_MEDIA_TYPE = {"image": "image/png", "video": "video/mp4", "voice": "audio/wav",
                     "copy": "text/plain"}
STUDIO_TITLE = {"image": "Image", "video": "Video", "voice": "Voice", "copy": "Copy"}


def studio_asset_data(kind: str, campaign_id: Any = None, campaign_name: str | None = None,
                      variant_of: Any = None) -> dict[str, Any]:
    """A Studio asset's card: its kind as the title and its media type. Never
    the prompt or the copy: those are what a person or an agent typed."""
    out: dict[str, Any] = {"object": {"is": "file", "title": STUDIO_TITLE.get(kind, "Asset"),
                                      "mediaType": STUDIO_MEDIA_TYPE.get(kind, "application/octet-stream")}}
    links = _part_of(campaign_id, campaign_name)
    if variant_of:
        links.append({"rel": "from", "urn": urn("asset", variant_of), "is": "file"})
    if links:
        out["links"] = links
    return out


# -------------------------------------------------------------- envelope

_B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def bus_event_id(at: datetime, type_: str, record_id: str, change: str) -> str:
    """A ULID-layout id deterministic in (type, record, change): the time part
    is when it happened, the rest a hash of the three (Scalar's busEventId)."""
    t = max(0, int(at.timestamp() * 1000))
    ts = ""
    for _ in range(10):
        ts = _B32[t % 32] + ts
        t //= 32
    digest = hashlib.sha256(f"{type_}:{record_id}:{change}".encode()).digest()
    return ts + "".join(_B32[b % 32] for b in digest[:16])


def idempotency_key(type_: str, subject: str, event_id: str) -> str:
    """The bus stores one event per (org, app, key). Same type, record and id, same key."""
    return "marketer_" + hashlib.sha256(f"{type_}\0{subject}\0{event_id}".encode()).hexdigest()[:40]


def _iso(at: datetime) -> str:
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def build_envelope(
    *, name: str, kind: str, record_id: str, at: datetime, change: str, org_id: str,
    data: dict[str, Any], traceparent: str | None = None,
) -> dict[str, Any]:
    type_ = EVENT_TYPES[name]
    subject = urn(kind, record_id)
    event_id = bus_event_id(at, type_, str(record_id), change)
    env: dict[str, Any] = {
        "specversion": "1.0",
        "id": event_id,
        "source": SOURCE,
        "type": type_,
        "time": _iso(at),
        "subject": subject,
        "datacontenttype": "application/json",
        "data": data,
        "orgid": org_id,
        "actortype": "system",
        "actorid": APP_ID,
        "idempotencykey": idempotency_key(type_, subject, event_id),
    }
    if traceparent:
        env["traceparent"] = traceparent
    return env


def dedupe_key(type_: str, subject: str, change: str) -> str:
    return hashlib.sha256(f"{type_}\0{subject}\0{change}".encode()).hexdigest()


# -------------------------------------------------------- delivery rules

PublishVerdict = Literal["published", "retry", "dead"]


def publish_verdict(status: int | None, body: Any = None) -> PublishVerdict:
    """How the drain reads the bus's answer to POST /v1/events (contract
    ``publishVerdict``). 2xx published; 400, 403, 404, 422 and the 429
    ``unlinked_budget`` refusal final; a network failure (None), 401, 408,
    409, 425, any other 429 and every 5xx retried."""
    if status is None:
        return "retry"
    if 200 <= status < 300:
        return "published"
    code = body.get("code") if isinstance(body, dict) else None
    if status == 429:
        return "dead" if code == "unlinked_budget" else "retry"
    if status in (401, 408, 409, 425) or status >= 500:
        return "retry"
    return "dead"


@dataclass(frozen=True)
class DeliveryPolicy:
    max_attempts: int = 8
    base_delay_s: float = 30.0
    max_delay_s: float = 3600.0
    lease_s: float = 11 * 60.0
    call_timeout_s: float = 10.0


DELIVERY_POLICY = DeliveryPolicy()
DEAD_LETTER_RETENTION = timedelta(days=30)
SENT_RETENTION = timedelta(days=7)


def retry_delay_s(attempts: int, policy: DeliveryPolicy = DELIVERY_POLICY) -> float:
    """The wait before the next attempt after `attempts` failed ones."""
    n = max(1, int(attempts))
    return min(policy.base_delay_s * 2 ** (n - 1), policy.max_delay_s)


# ---------------------------------------------------------------- config


def publish_config() -> admetos_bus.BusConfig | None:
    """The bus settings publishing needs: the issuer and client (for the
    machine token) and the events URL. Unlike subscribing, no webhook key."""
    cfg = admetos.config()
    events_url = settings.admetos_events_url.strip().rstrip("/")
    if cfg is None or not events_url or not admetos_bus._usable(events_url):
        return None
    return admetos_bus.BusConfig(
        issuer=cfg.issuer, client_id=cfg.client_id, client_secret=cfg.client_secret,
        events_url=events_url, secret_key=b"",
    )


# ----------------------------------------------------------------- queue


async def _org_for(conn: Any, user_id: str) -> str | None:
    return await conn.fetchval("select admetos_org_id from users where id = $1", user_id)


async def _write(
    conn: Any, *, user_id: str, name: str, kind: str, record_id: str, at: datetime,
    change: str, data: dict[str, Any],
) -> bool:
    if publish_config() is None:
        return False
    org_id = await _org_for(conn, user_id)
    if not org_id:
        return False
    env = build_envelope(
        name=name, kind=kind, record_id=record_id, at=at, change=change, org_id=org_id,
        data=data, traceparent=admetos_bus.traceparent(),
    )
    status = await conn.execute(
        """insert into admetos_outbox
               (id, dedupe_key, org_id, user_id, type, subject, envelope)
           values ($1, $2, $3, $4, $5, $6, $7::jsonb)
           on conflict do nothing""",
        env["id"], dedupe_key(env["type"], env["subject"], change), org_id, user_id,
        env["type"], env["subject"], json.dumps(env),
    )
    return status.endswith(" 1")


async def queue_campaign(conn: Any, campaign_id: UUID, name: EventName) -> bool:
    """campaign.created or campaign.updated, as the transaction sees the row now."""
    row = await conn.fetchrow(
        "select id, user_id, name, status, created_at, updated_at from campaigns where id = $1",
        campaign_id)
    if row is None:
        return False
    at = row["created_at"] if name == "campaign.created" else row["updated_at"]
    change = "created" if name == "campaign.created" else f"{row['status']}@{_iso(at)}"
    return await _write(
        conn, user_id=row["user_id"], name=name, kind="campaign", record_id=str(row["id"]),
        at=at, change=change, data=campaign_data(row["name"], row["status"]))


async def queue_article_published(conn: Any, article_id: UUID) -> bool:
    """asset.published for a published article. Its published_at names the
    change, so publishing the same version twice is one event."""
    row = await conn.fetchrow(
        """select a.id, a.user_id, coalesce(nullif(a.title, ''), a.topic) as title,
                  a.published_at, a.publication_state, a.campaign_id, c.name as campaign_name
             from articles a left join campaigns c on c.id = a.campaign_id
            where a.id = $1""",
        article_id)
    if row is None or row["publication_state"] != "published" or row["published_at"] is None:
        return False
    at = row["published_at"]
    return await _write(
        conn, user_id=row["user_id"], name="asset.published", kind="article",
        record_id=str(row["id"]), at=at, change=f"published@{_iso(at)}",
        data=article_data(row["title"] or "", row["campaign_id"], row["campaign_name"]))


async def queue_video_published(conn: Any, job_id: UUID, *, at: datetime | None = None) -> bool:
    """asset.published for a video its platform confirmed posting. The post
    id names the change, so Ayrshare repeating its webhook is one event."""
    row = await conn.fetchrow(
        """select j.id, j.user_id, j.platform, j.campaign_id, c.name as campaign_name,
                  j.payload->>'provider_post_id' as post_id,
                  j.payload->'script'->'idea'->>'topic' as topic
             from jobs j left join campaigns c on c.id = j.campaign_id
            where j.id = $1""",
        job_id)
    if row is None or not row["post_id"]:
        return False
    title = row["topic"] or f"Video for {row['platform']}"
    return await _write(
        conn, user_id=row["user_id"], name="asset.published", kind="video",
        record_id=str(row["id"]), at=at or datetime.now(UTC),
        change=f"posted@{row['post_id']}",
        data=video_data(title, row["campaign_id"], row["campaign_name"]))


async def queue_studio_asset_published(conn: Any, asset_id: UUID) -> bool:
    """asset.published for a Studio asset first used in a posted video. Its
    published_at names the change, so linking the same post twice is one event."""
    row = await conn.fetchrow(
        """select s.id, s.user_id, s.kind, s.published_at, s.variant_of, s.campaign_id,
                  c.name as campaign_name
             from studio_assets s left join campaigns c on c.id = s.campaign_id
            where s.id = $1""",
        asset_id)
    if row is None or row["published_at"] is None:
        return False
    at = row["published_at"]
    return await _write(
        conn, user_id=row["user_id"], name="asset.published", kind="asset",
        record_id=str(row["id"]), at=at, change=f"published@{_iso(at)}",
        data=studio_asset_data(row["kind"], row["campaign_id"], row["campaign_name"],
                               row["variant_of"]))


# ----------------------------------------------------------------- drain


@dataclass
class Outcome:
    kind: Literal["published", "retry", "dead"]
    reason: str = ""


async def publish(envelope: dict[str, Any], cfg: admetos_bus.BusConfig,
                  send: admetos_bus.Send | None = None) -> Outcome:
    """One attempt at one envelope, in the envelope's own trace. The caller
    owns retries. The reason names a status or a code, never a body."""
    admetos_bus.continue_trace(envelope.get("traceparent"))
    send = send or admetos_bus._default_send
    try:
        token = await admetos_bus.machine_token(cfg, envelope["orgid"], "events:publish", send)
    except admetos_bus.BusError as e:
        reason = str(e)
        # No installation or a refused client is an answer; an outage is not.
        return Outcome("dead" if reason.startswith("installation refused") else "retry", reason)
    try:
        res = await admetos_bus._admetos_call(
            send, "POST", f"{cfg.events_url}/v1/events",
            headers={"authorization": f"Bearer {token}", "content-type": "application/json",
                     "accept": "application/json"},
            content=json.dumps({"events": [envelope]}).encode(),
        )
    except httpx.HTTPError as e:
        return Outcome("retry", f"bus unreachable: {type(e).__name__}")
    body: Any = None
    if not (200 <= res.status_code < 300):
        try:
            body = res.json()
        except Exception:  # noqa: BLE001 - a body that is not JSON has no code
            body = None
    verdict = publish_verdict(res.status_code, body)
    if verdict == "published":
        return Outcome("published")
    if res.status_code == 401:
        admetos_bus.evict_token(cfg, envelope["orgid"], "events:publish")
    code = body.get("code") if isinstance(body, dict) else None
    reason = f"bus HTTP {res.status_code}" + (f" {code}" if isinstance(code, str) and code.isidentifier() else "")
    return Outcome(verdict, reason)


async def drain(
    *, cfg: admetos_bus.BusConfig | None = None, send: admetos_bus.Send | None = None,
    limit: int = 50, now: datetime | None = None,
) -> dict[str, int]:
    """Publish what is due, oldest first. Never raises."""
    out = {"published": 0, "retried": 0, "dropped": 0}
    cfg = cfg if cfg is not None else publish_config()
    if cfg is None:
        return out
    from .db import get_pool  # noqa: PLC0415

    now = now or datetime.now(UTC)
    pool = await get_pool()
    await pool.execute(
        """delete from admetos_outbox
            where (dropped_at is not null and dropped_at < $1)
               or (published_at is not null and published_at < $2)""",
        now - DEAD_LETTER_RETENTION, now - SENT_RETENTION)
    due = await pool.fetch(
        """select id, envelope, attempts from admetos_outbox
            where published_at is null and dropped_at is null and next_attempt_at <= $1
            order by created_at asc limit $2""",
        now, limit)
    for row in due:
        claim = uuid4()
        claimed = await pool.fetchval(
            """update admetos_outbox set claim_id = $2, next_attempt_at = $3
                where id = $1 and published_at is null and dropped_at is null
                  and next_attempt_at <= $4
               returning id""",
            row["id"], claim, now + timedelta(seconds=DELIVERY_POLICY.lease_s), now)
        if claimed is None:
            continue
        envelope = row["envelope"]
        if isinstance(envelope, str):
            envelope = json.loads(envelope)
        try:
            outcome = await publish(envelope, cfg, send)
        except Exception as e:  # noqa: BLE001 - one row never stops the drain
            outcome = Outcome("retry", type(e).__name__)
        attempts = row["attempts"] + 1
        if outcome.kind == "published":
            await pool.execute(
                """update admetos_outbox set published_at = $3, attempts = $4, claim_id = null,
                          last_error = null
                    where id = $1 and claim_id = $2""",
                row["id"], claim, datetime.now(UTC), attempts)
            out["published"] += 1
        elif outcome.kind == "retry" and attempts < DELIVERY_POLICY.max_attempts:
            await pool.execute(
                """update admetos_outbox set attempts = $3, claim_id = null, last_error = $4,
                          next_attempt_at = $5
                    where id = $1 and claim_id = $2""",
                row["id"], claim, attempts, outcome.reason[:500],
                now + timedelta(seconds=retry_delay_s(attempts)))
            out["retried"] += 1
        else:
            await pool.execute(
                """update admetos_outbox set dropped_at = $3, attempts = $4, claim_id = null,
                          last_error = $5
                    where id = $1 and claim_id = $2""",
                row["id"], claim, now, attempts, outcome.reason[:500])
            # One line per dead letter, with its trace; never the event's data.
            log.warning("admetos.outbox: dropped %s trace=%s: %s", row["id"],
                        admetos_bus.trace_id_of(envelope.get("traceparent")), outcome.reason)
            out["dropped"] += 1
    return out


async def safe_drain() -> dict[str, int] | dict[str, str]:
    """The cron's call: the drain, or why it did not run. Never raises."""
    try:
        return await drain()
    except Exception as e:  # noqa: BLE001 - a cron tick never fails on the outbox
        log.warning("admetos.outbox: drain failed: %s", type(e).__name__)
        return {"error": type(e).__name__}


async def dead_letters(limit: int = 200) -> list[dict[str, Any]]:
    """Dead letters, newest first, in the contract's DeadLetter shape: which
    event, how many attempts, the last error and when. Never its data."""
    from .db import get_pool  # noqa: PLC0415

    pool = await get_pool()
    rows = await pool.fetch(
        """select id, type, subject, org_id, attempts, last_error, dropped_at, redriven_at
             from admetos_outbox where dropped_at is not null
            order by dropped_at desc limit $1""",
        limit)
    out = []
    for r in rows:
        d: dict[str, Any] = {
            "eventId": r["id"], "type": r["type"], "subject": r["subject"],
            "orgid": r["org_id"], "attempts": max(1, r["attempts"]),
            "error": r["last_error"] or "unknown",
            "failedAt": int(r["dropped_at"].timestamp() * 1000),
        }
        if r["redriven_at"]:
            d["redrivenAt"] = int(r["redriven_at"].timestamp() * 1000)
        out.append(d)
    return out


async def redrive(event_id: str, now: datetime | None = None) -> bool:
    """Put a dead letter back: due now, a fresh set of attempts, the same
    envelope (so the bus dedupes it if an earlier attempt landed)."""
    from .db import get_pool  # noqa: PLC0415

    now = now or datetime.now(UTC)
    pool = await get_pool()
    status = await pool.execute(
        """update admetos_outbox set dropped_at = null, attempts = 0, next_attempt_at = $2,
                  claim_id = null, redriven_at = $2
            where id = $1 and dropped_at is not null""",
        event_id, now)
    return status.endswith(" 1")


__all__ = [
    "DELIVERY_POLICY", "EVENT_TYPES", "OBJECTS", "PUBLISHES", "build_envelope", "dead_letters",
    "drain", "publish", "publish_config", "publish_verdict", "queue_article_published",
    "queue_campaign", "queue_studio_asset_published", "queue_video_published", "redrive", "retry_delay_s", "safe_drain", "urn",
]
