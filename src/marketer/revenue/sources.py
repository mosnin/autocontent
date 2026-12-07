"""Revenue sources: where "this deal closed" comes from.

Marketer never owns a CRM. A revenue source reports a deal's state, named by
the deal's own URN in the system that owns it, and Marketer keeps what it was
told plus who told it. One interface, two sources today:

- ``api``: a person or an agent posts an outcome over the REST API (the
  provider-neutral path; any CRM can feed it). Recorded as ``api_reported``.
- ``scalar``: Scalar publishes deal events on the Admetos event bus; the bus
  delivers them here signed (``admetos-signature``). Recorded as
  ``signed_source``. The deal is ``urn:admetos:scalar:deal:<id>`` and the
  person it is about rides as an ``about`` link, the shared model's way of
  saying who a record concerns.

Callix also spoke to Twilio, CallRail and iClosed for calls. Those are call
sources, not revenue sources, and did not come across. Callix had no Stripe
integration, so there is no Stripe source.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from .contracts import CURRENCIES, OutcomeState, parse_urn, subject_problem

SIGNATURE_MAX_AGE_SECONDS = 300


class SourceRefused(Exception):
    """A source payload that must not become an outcome. `status` is the
    HTTP status the webhook answers with."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class SourceOutcome:
    """A normalized report from any source, before it is stored."""

    source: str
    event_id: str
    source_ref: str
    subject: str | None
    state: OutcomeState
    value_minor: int
    currency: str
    closed_at: datetime | None
    observed_at: datetime
    evidence_level: str
    raw_sha256: str
    org_id: str | None = None


class RevenueSource(Protocol):
    """What every revenue source provides. `name` is stored on each outcome;
    `configured` decides whether the source accepts anything at all."""

    name: str

    def configured(self) -> bool: ...

    def describe(self) -> dict: ...


# ----------------------------------------------------------------- helpers


def _parse_time(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise SourceRefused(422, f"{field} must be an RFC 3339 time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as e:
        raise SourceRefused(422, f"{field} must be an RFC 3339 time") from e
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def validate_outcome_fields(
    *, source_ref: str, subject: str | None, state: str, value_minor: int, currency: str
) -> None:
    if parse_urn(source_ref) is None:
        raise SourceRefused(422, "source_ref must be an object URN (urn:admetos:<app>:<kind>:<id>)")
    if subject is not None and (why := subject_problem(subject)):
        raise SourceRefused(422, why)
    if state not in ("open", "won", "lost"):
        raise SourceRefused(422, "state must be open, won or lost")
    if not isinstance(value_minor, int) or isinstance(value_minor, bool) or value_minor < 0:
        raise SourceRefused(422, "value_minor must be a non-negative integer (minor units)")
    if value_minor > 10**13:
        raise SourceRefused(422, "value_minor is implausibly large")
    if currency not in CURRENCIES:
        raise SourceRefused(422, f"currency must be one of {', '.join(CURRENCIES)}")


# --------------------------------------------------------------------- api


class ApiSource:
    name = "api"

    def configured(self) -> bool:
        return True

    def describe(self) -> dict:
        return {
            "name": self.name,
            "label": "API",
            "configured": True,
            "evidence_level": "api_reported",
        }


# ------------------------------------------------------------------- scalar

SCALAR_EVENT_TYPES = (
    "com.admetos.scalar.deal.updated",
    "com.admetos.scalar.deal.won",
    "com.admetos.scalar.deal.lost",
)
_STAGE = {"won": "won", "lost": "lost"}


def verify_admetos_signature(
    header: str | None, body: bytes, secrets: list[str], *, now: float | None = None
) -> None:
    """`admetos-signature: t=<unix>,v1=<hex>` where v1 is
    HMAC-SHA256(secret, t + "." + body). Any secret may match (rotation).
    Refuses anything older than five minutes. Raises SourceRefused(401)."""
    if not header:
        raise SourceRefused(401, "missing admetos-signature")
    parts: dict[str, list[str]] = {}
    for piece in header.split(","):
        k, _, v = piece.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        t = int(parts["t"][0])
    except (KeyError, ValueError) as e:
        raise SourceRefused(401, "malformed admetos-signature") from e
    if abs((now if now is not None else time.time()) - t) > SIGNATURE_MAX_AGE_SECONDS:
        raise SourceRefused(401, "admetos-signature is too old")
    signed = f"{t}.".encode() + body
    for secret in secrets:
        expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(expected, got) for got in parts.get("v1", [])):
            return
    raise SourceRefused(401, "admetos-signature does not match")


class ScalarSource:
    name = "scalar"

    def __init__(self, secrets: list[str]) -> None:
        self._secrets = [s for s in secrets if s]

    def configured(self) -> bool:
        return bool(self._secrets)

    def describe(self) -> dict:
        return {
            "name": self.name,
            "label": "Scalar",
            "configured": self.configured(),
            "evidence_level": "signed_source",
            "event_types": list(SCALAR_EVENT_TYPES),
        }

    def parse(self, body: bytes, signature: str | None, *, now: float | None = None) -> SourceOutcome:
        """Verify and normalize one bus delivery. Fail closed: unconfigured
        is 503, a bad signature 401, anything malformed 422."""
        if not self.configured():
            raise SourceRefused(503, "the Scalar revenue source is not configured")
        verify_admetos_signature(signature, body, self._secrets, now=now)
        try:
            env = json.loads(body)
        except ValueError as e:
            raise SourceRefused(422, "body is not JSON") from e
        if not isinstance(env, dict):
            raise SourceRefused(422, "body is not a CloudEvents envelope")
        etype = env.get("type")
        if etype not in SCALAR_EVENT_TYPES:
            raise SourceRefused(422, f"unsupported event type {etype!r}")
        event_id = env.get("id")
        if not isinstance(event_id, str) or not event_id or len(event_id) > 128:
            raise SourceRefused(422, "event id missing")
        org_id = env.get("orgid")
        if not isinstance(org_id, str) or not org_id:
            raise SourceRefused(422, "orgid missing")
        subject_urn = env.get("subject")
        parsed = parse_urn(subject_urn) if isinstance(subject_urn, str) else None
        if parsed is None or parsed.app != "scalar" or parsed.kind != "deal":
            raise SourceRefused(422, "subject must be urn:admetos:scalar:deal:<id>")
        data = env.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("deal"), dict):
            raise SourceRefused(422, "data.deal missing")
        deal = data["deal"]
        stage = str(deal.get("stage", "")).lower()
        state: OutcomeState = _STAGE.get(stage, "open")  # type: ignore[assignment]
        person: str | None = None
        for link in data.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "about" and link.get("is") == "person":
                person = link.get("urn")
                break
        value_minor = deal.get("value_minor", 0)
        currency = deal.get("currency", "USD")
        validate_outcome_fields(
            source_ref=subject_urn, subject=person, state=state,
            value_minor=value_minor, currency=currency,
        )
        closed_at = _parse_time(deal["closed_at"], "data.deal.closed_at") if deal.get("closed_at") else None
        observed_at = _parse_time(env.get("time"), "time")
        return SourceOutcome(
            source=self.name, event_id=event_id, source_ref=subject_urn, subject=person,
            state=state, value_minor=value_minor, currency=currency,
            closed_at=closed_at, observed_at=observed_at, evidence_level="signed_source",
            raw_sha256=hashlib.sha256(body).hexdigest(), org_id=org_id,
        )


def scalar_source() -> ScalarSource:
    from ..config import settings

    return ScalarSource([s.strip() for s in settings.revenue_scalar_webhook_secrets.split(",")])


def all_sources() -> list[RevenueSource]:
    return [ApiSource(), scalar_source()]
