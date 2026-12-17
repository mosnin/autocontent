"""Revenue: the records the proof engine reasons over.

Pure data, no I/O. The repo layer turns database rows into these and the
engine (``engine.py``) only ever sees them, so every rule about what counts
as proof is testable without Postgres.

Four nouns, carried over from Callix (the revenue-proof engine this product
absorbed):

- **Consent**: a subject's recorded choice for one purpose. Append-only; the
  latest record for (subject, purpose) is the current state.
- **Touch**: one consented contact between a subject and a Marketer campaign
  (an ad click, an article read, a video view), named by the campaign's
  Admetos URN.
- **Outcome**: a deal's state as a revenue source reported it (won, lost,
  open), named by the deal's own URN in the system that owns it. Marketer
  never owns the CRM record; it keeps what it was told and who told it.
- **Attribution run**: a descriptive, reproducible join of the three, with
  the evidence behind every row. Never causal.

Money is integer minor units plus a currency code. Floats never touch it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

ENGINE_VERSION = "marketer.revenue.v2"

Purpose = Literal["attribution", "conversion_feedback"]
ConsentState = Literal["granted", "denied", "revoked"]
OutcomeState = Literal["open", "won", "lost"]
Channel = Literal["ads", "press", "studio", "campaigns"]
AttributionModel = Literal["last_eligible_touch", "first_eligible_touch"]
# How much the record that says "this deal closed" can be trusted:
#   signed_source - delivered by a revenue source whose signature we verified
#   api_reported  - posted to the API by a person or an agent token
EvidenceLevel = Literal["signed_source", "api_reported"]

PURPOSES: tuple[str, ...] = ("attribution", "conversion_feedback")
CONSENT_STATES: tuple[str, ...] = ("granted", "denied", "revoked")
OUTCOME_STATES: tuple[str, ...] = ("open", "won", "lost")
MODELS: tuple[str, ...] = ("last_eligible_touch", "first_eligible_touch")
CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "CAD", "AUD")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
# ISO 4217 minor-unit exponents for the currencies a source may report.
# Marketer stores hundredths; a source's minor units are scaled by these.
CURRENCY_EXPONENTS: dict[str, int] = {
    "USD": 2, "EUR": 2, "GBP": 2, "CAD": 2, "AUD": 2, "CHF": 2, "SEK": 2,
    "NOK": 2, "DKK": 2, "NZD": 2, "SGD": 2, "HKD": 2, "INR": 2, "BRL": 2,
    "MXN": 2, "ZAR": 2, "PLN": 2, "JPY": 0, "KRW": 0, "BHD": 3, "KWD": 3,
    "OMR": 3, "JOD": 3, "TND": 3,
}
# Why a reported deal cannot carry revenue.
NOT_CREDITABLE_REASONS: tuple[str, ...] = ("no_amount", "currency_unsupported", "amount_not_exact", "missing_close_time", "conflicting_revision")

# --------------------------------------------------------------------- names

# `urn:admetos:<app>:<kind>:<id>` (see @admetos/contracts objects.ts). Same
# pattern, so a URN valid here is valid everywhere in the shared model.
URN_RE = re.compile(
    r"^urn:admetos:([a-z][a-z0-9-]*[a-z0-9]):([a-z][a-z0-9_]{0,39}):([A-Za-z0-9._~-]{1,128})$"
)

# The Marketer objects a touch may credit, by channel. A touch names one of
# these and the route checks the caller owns it.
CAMPAIGN_KINDS: dict[str, Channel] = {
    "ad_campaign": "ads",
    "article": "press",
    "video": "studio",
    "campaign": "campaigns",
}

# A subject is who a touch and an outcome are about. It must be an opaque
# handle: a person URN from the shared model, or a sha256 the caller computed
# itself. Raw emails, phone numbers and names are refused, never stored.
_HASH_SUBJECT = re.compile(r"^sha256:[0-9a-f]{64}$")
_PHONEISH = re.compile(r"\d[\s().-]{0,3}\d[\s().-]{0,3}\d[\s().-]{0,3}\d[\s().-]{0,3}\d[\s().-]{0,3}\d[\s().-]{0,3}\d")


@dataclass(frozen=True)
class ParsedUrn:
    app: str
    kind: str
    id: str


def parse_urn(value: str) -> ParsedUrn | None:
    m = URN_RE.match(value or "")
    if not m:
        return None
    return ParsedUrn(app=m.group(1), kind=m.group(2), id=m.group(3))


def format_urn(app: str, kind: str, local_id: str) -> str:
    urn = f"urn:admetos:{app}:{kind}:{local_id}"
    if parse_urn(urn) is None:
        raise ValueError(f"cannot form an object urn from {app}/{kind}/{local_id}")
    return urn


def campaign_channel(urn: str) -> Channel | None:
    """The channel a Marketer campaign URN belongs to, or None when the URN
    is not one of Marketer's creditable objects."""
    p = parse_urn(urn)
    if p is None or p.app != "marketer":
        return None
    return CAMPAIGN_KINDS.get(p.kind)


def subject_problem(value: str) -> str | None:
    """Why a subject handle is unacceptable, or None when it is fine."""
    if not value or len(value) > 256:
        return "subject must be 1 to 256 characters"
    # Scalar uses UUIDs. A legitimate opaque reference can contain a run of digits.
    if re.fullmatch(r"urn:admetos:scalar:contact:[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", value, re.IGNORECASE):
        return None
    if _HASH_SUBJECT.match(value):
        return None
    if "@" in value or _PHONEISH.search(value.split(":")[-1] if value.startswith("urn:") else value):
        return "subject looks like an email or phone number; send a person URN or sha256:<hex>"
    p = parse_urn(value)
    if p is None:
        return "subject must be a person URN (urn:admetos:<app>:<kind>:<id>) or sha256:<64 hex>"
    return None


# ------------------------------------------------------------------- records


@dataclass(frozen=True)
class Consent:
    id: str
    subject: str
    purpose: Purpose
    state: ConsentState
    captured_at: datetime
    policy_version: str


@dataclass(frozen=True)
class Touch:
    id: str
    subject: str
    campaign_urn: str
    channel: Channel
    occurred_at: datetime


@dataclass(frozen=True)
class Outcome:
    id: str
    source: str
    source_ref: str
    subject: str | None
    state: OutcomeState
    value_minor: int | None
    currency: str | None
    closed_at: datetime | None
    observed_at: datetime
    evidence_level: EvidenceLevel
    # Set when the deal cannot carry revenue (see NOT_CREDITABLE_REASONS).
    # Such a deal is never credited and never sent as a conversion.
    not_creditable: str | None = None


@dataclass(frozen=True)
class Policy:
    """A user's revenue policy. Defaults are the safe side of every switch:
    nothing leaves Marketer, every conversion needs a person, and only a
    signed source can prove a deal closed."""

    deliveries_enabled: bool = False
    require_approval: bool = True
    require_signed_source: bool = True
    min_outcomes_for_proof: int = 3
    model: AttributionModel = "last_eligible_touch"
    window_days: int = 30


@dataclass
class EvidenceStep:
    """One link in the chain behind a conclusion. `ref` is always a record
    id or URN a reader can look up; `detail` is a short machine phrase."""

    kind: Literal["outcome", "identity", "consent", "touch", "credit"]
    ref: str
    detail: str
    at: str | None = None


@dataclass
class OutcomeEvidence:
    outcome_id: str
    source_ref: str
    state: OutcomeState
    value_minor: int | None
    currency: str | None
    attributed: bool
    campaign_urn: str | None
    reason: str
    evidence_level: EvidenceLevel = "api_reported"
    chain: list[EvidenceStep] = field(default_factory=list)
    eligible_touch_ids: list[str] = field(default_factory=list)
    source: str = ""
    closed_at: str | None = None
    observed_at: str | None = None
    not_creditable: str | None = None


@dataclass
class AttributionRow:
    campaign_urn: str
    channel: Channel
    currency: str
    revenue_minor: int
    won_outcomes: int
    outcome_ids: list[str]
    touch_ids: list[str]
    # Won outcomes in this row whose source signature was verified.
    signed_outcomes: int = 0


@dataclass
class AttributionRun:
    version: str
    model: AttributionModel
    window_days: int
    as_of: str
    mode: Literal["descriptive_attribution"]
    incrementality: Literal["not_measured"]
    rows: list[AttributionRow]
    outcomes: list[OutcomeEvidence]
    # Counts: outcomes, won, attributed, unattributed, touches, subjects.
    totals: dict[str, int]
    # Per currency, never summed across currencies:
    # {"USD": {"won_minor": ..., "attributed_minor": ...}}
    revenue: dict[str, dict[str, int]]
    # Distinct consented subjects each campaign reached, for rate guards.
    reach: dict[str, int]
    limitations: list[str]
