"""Revenue sources: where "this deal closed" comes from.

Marketer never owns a CRM. A revenue source reports a deal's state, named by
the deal's own URN in the system that owns it, and Marketer keeps what it was
told plus who told it. One interface, two sources today:

- ``api``: a person or an agent posts an outcome over the REST API (the
  provider-neutral path; any CRM can feed it). Recorded as ``api_reported``.
- ``scalar``: Scalar publishes closures, corrections and reopenings on the Admetos
  event bus; Marketer subscribes per org (``marketer.admetos_bus``) and the
  bus delivers them here signed (``admetos-signature``). Recorded as
  ``signed_source``. The deal is ``urn:admetos:scalar:deal:<id>``, its value
  rides as ``data.amount`` (integer minor units, or null when Scalar has
  none) and ``data.currency``, and the person it is about is an ``about``
  link to ``urn:admetos:scalar:contact:<id>``, the shared model's way of
  saying who a record concerns.

Callix also spoke to Twilio, CallRail and iClosed for calls. Those are call
sources, not revenue sources, and did not come across. Callix had no Stripe
integration, so there is no Stripe source.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from ..admetos_bus import CONSUMED_EVENT_TYPES, bus_config, check_signature
from .contracts import (
    CURRENCIES,
    CURRENCY_EXPONENTS,
    CURRENCY_RE,
    OutcomeState,
    parse_urn,
    subject_problem,
)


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
    value_minor: int | None
    currency: str | None
    closed_at: datetime | None
    observed_at: datetime
    evidence_level: str
    raw_sha256: str
    org_id: str | None = None
    # Why this deal cannot carry revenue (no_amount, currency_unsupported,
    # amount_not_exact), or None when it can.
    not_creditable: str | None = None
    # The deal's name as its source published it (the card title).
    title: str | None = None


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
        parsed = datetime.fromisoformat(value)
    except ValueError as e:
        raise SourceRefused(422, f"{field} must be an RFC 3339 time") from e
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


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

# Exactly what Scalar publishes for deals (Scalar src/lib/admetos/objects.ts
# SCALAR_EVENT_TYPES and dealEventData; pinned by tests/test_scalar_contract.py).
SCALAR_EVENT_TYPES = CONSUMED_EVENT_TYPES
_CARD_STATES: dict[str, dict[str, OutcomeState]] = {
    "com.admetos.scalar.deal.won": {"done": "won"},
    "com.admetos.scalar.deal.lost": {"canceled": "lost"},
    "com.admetos.scalar.deal.corrected": {"done": "won", "canceled": "lost"},
    "com.admetos.scalar.deal.reopened": {"open": "open", "active": "open"},
}


def verify_admetos_signature(
    header: str | None, body: bytes, secrets: list[str], *, now: float | None = None
) -> None:
    """The bus's signature (Admetos docs/specs/events.md). Raises
    SourceRefused(401) on anything but a fresh match."""
    result = check_signature(secrets, body, header, now=now)
    if result != "ok":
        raise SourceRefused(401, {
            "missing": "missing admetos-signature",
            "malformed": "malformed admetos-signature",
            "stale": "admetos-signature is too old",
        }.get(result, "admetos-signature does not match"))


def peek_org(body: bytes) -> str | None:
    """The envelope's org, read before verifying only to choose whose
    secrets to try. Nothing else is trusted until the signature matches."""
    try:
        env = json.loads(body)
    except ValueError:
        return None
    org = env.get("orgid") if isinstance(env, dict) else None
    return org if isinstance(org, str) and 0 < len(org) <= 256 else None


def creditable_value(amount: object, currency: object) -> tuple[int | None, str | None, str | None]:
    """Scalar's `amount` (integer minor units of `currency`, ISO 4217) as
    Marketer's value: (value_minor in hundredths, currency, not_creditable_reason).

    Marketer counts money in hundredths of the currency unit. A currency
    with another exponent is scaled by it; one Marketer does not count, an
    amount that is not a whole number of hundredths, or no amount at all is
    kept on the ledger as not creditable, with the reason."""
    if amount is None or currency is None:
        return None, currency if isinstance(currency, str) else None, "no_amount"
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise SourceRefused(422, "data.amount must be a non-negative integer or null")
    if not isinstance(currency, str) or not CURRENCY_RE.match(currency):
        raise SourceRefused(422, "data.currency must be an ISO 4217 code or null")
    exponent = CURRENCY_EXPONENTS.get(currency)
    if exponent is None or currency not in CURRENCIES:
        return amount, currency, "currency_unsupported"
    if exponent <= 2:
        cents = amount * 10 ** (2 - exponent)
    elif amount % 10 ** (exponent - 2):
        return amount, currency, "amount_not_exact"
    else:
        cents = amount // 10 ** (exponent - 2)
    if cents > 10**13:
        raise SourceRefused(422, "data.amount is implausibly large")
    return cents, currency, None


class ScalarSource:
    name = "scalar"

    def configured(self) -> bool:
        return bus_config() is not None

    def describe(self) -> dict:
        return {
            "name": self.name,
            "label": "Scalar",
            "configured": self.configured(),
            "evidence_level": "signed_source",
            "event_types": list(SCALAR_EVENT_TYPES),
        }

    def parse(
        self, body: bytes, signature: str | None, secrets: list[str], *, now: float | None = None
    ) -> SourceOutcome:
        """Verify and normalize one bus delivery against the delivering
        org's subscription secrets. Fail closed: a bad signature is 401,
        anything malformed 422."""
        verify_admetos_signature(signature, body, [s for s in secrets if s], now=now)
        try:
            env = json.loads(body)
        except ValueError as e:
            raise SourceRefused(422, "body is not JSON") from e
        if not isinstance(env, dict) or env.get("specversion") != "1.0":
            raise SourceRefused(422, "body is not a CloudEvents 1.0 envelope")
        if env.get("source") != "adm://scalar":
            raise SourceRefused(422, "source must be adm://scalar")
        etype = env.get("type")
        if not isinstance(etype, str) or etype not in _CARD_STATES:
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
        if not isinstance(data, dict):
            raise SourceRefused(422, "data missing")
        card = data.get("object")
        if not isinstance(card, dict) or card.get("is") != "work":
            raise SourceRefused(422, "data.object must be a work card")
        card_state = card.get("state")
        if not isinstance(card_state, str) or card_state not in _CARD_STATES[etype]:
            raise SourceRefused(422, f"data.object.state does not match {etype}")
        state = _CARD_STATES[etype][card_state]
        title = card.get("title")
        title = title.strip()[:200] if isinstance(title, str) and title.strip() else None
        person: str | None = None
        links = data.get("links") or []
        if not isinstance(links, list):
            raise SourceRefused(422, "data.links must be a list")
        for link in links:
            if (isinstance(link, dict) and link.get("rel") == "about" and link.get("is") == "person"
                    and isinstance(link.get("urn"), str)):
                if person is not None and person != link["urn"]:
                    raise SourceRefused(422, "ambiguous deal contact")
                person = link["urn"]
        if person is not None and (why := subject_problem(person)):
            raise SourceRefused(422, why)
        value_minor, currency, not_creditable = creditable_value(data.get("amount"), data.get("currency"))
        observed_at = _parse_time(env.get("time"), "time")
        corrected = etype.endswith(".corrected")
        # Scalar's logical revision is a strictly increasing epoch millisecond.
        # The ledger already stores it without loss in observed_at. A redelivery
        # must keep this timestamp even when it arrives out of order.
        if corrected or state == "open" or "revision" in data:
            revision = data.get("revision")
            if type(revision) is not int or revision <= 0 or revision > 253402300799999:
                raise SourceRefused(422, "missing or invalid deal revision")
            if observed_at != datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=revision):
                raise SourceRefused(422, "revision does not match event time")
        if state == "open":
            if any(data.get(k) is not None for k in ("closedAt", "currency", "amount")):
                raise SourceRefused(422, "a reopened deal cannot carry a closed amount or date")
            closed_at = None
        elif corrected and data.get("closedAt") is None:
            # Old Scalar entries can predate close tracking. Never move these
            # bookings into the edit period by guessing their close date.
            closed_at = None
            not_creditable = "missing_close_time"
        else:
            closed_at = _parse_time(data["closedAt"], "closedAt") if "closedAt" in data else observed_at
            if closed_at > observed_at:
                raise SourceRefused(422, "close time follows observation")
        return SourceOutcome(
            source=self.name, event_id=event_id, source_ref=subject_urn, subject=person,
            state=state, value_minor=value_minor, currency=currency,
            closed_at=closed_at, observed_at=observed_at, evidence_level="signed_source",
            raw_sha256=hashlib.sha256(body).hexdigest(), org_id=org_id,
            not_creditable=not_creditable, title=title,
        )


def scalar_source() -> ScalarSource:
    return ScalarSource()


def all_sources() -> list[RevenueSource]:
    return [ApiSource(), scalar_source()]
