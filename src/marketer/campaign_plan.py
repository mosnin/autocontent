"""The campaign object's plan: goal, audience, channels and money.

A campaign (``campaigns``, migration 0021, extended by 0050) is one record an
agent can run: what it is for (a measurable goal), who it is for (an audience
stated as a query against the Admetos Graph), where it runs (channels), what
it may spend (its budget) and what it made (Studio assets, see
``marketer.studio``). Its owner is the account that made it (``user_id``).

Everything here is pure: shapes, validation and integer money.

* **Goal.** A metric and a whole-number target, optionally by a date. Money
  targets are in minor units. A goal with no number is not measurable, so it
  is refused.
* **Audience.** A Graph query stored as data, in the shape the Graph reads it
  (``GET /v1/graph/search`` or ``/v1/graph/neighbours``, Admetos ADR 0067),
  with the Graph's own bounds. It is never a list of names to guess from, and
  it is executed only when the Graph is configured
  (``marketer.campaign_audience``).
* **Money.** Integer minor units and an ISO 4217 code, never a float. The
  ledger meters USD, so a campaign's budget and spend are USD; the budget is
  stored exactly (``numeric(12,2)``) and read out in cents.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

CURRENCY = "USD"
_CENT = Decimal("0.01")

# --------------------------------------------------------------------- money


class Money(BaseModel):
    """An amount in integer minor units (cents for USD) and its currency."""

    model_config = ConfigDict(extra="forbid")
    amount_minor: StrictInt = Field(ge=0)
    currency: Literal["USD"] = CURRENCY


def to_minor(amount: Decimal) -> int:
    """Exact decimal dollars to integer cents, rounding half up at the cent.
    Refuses a float: binary floating point is never used for money here."""
    if isinstance(amount, float):
        raise TypeError("money is never a float; pass a Decimal")
    return int(Decimal(amount).quantize(_CENT, rounding=ROUND_HALF_UP) * 100)


def from_minor(amount_minor: int) -> Decimal:
    """Integer cents to exact decimal dollars (what ``budget_usd`` stores)."""
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int):
        raise TypeError("minor units are an integer")
    return (Decimal(amount_minor) / 100).quantize(_CENT)


def money(amount: Decimal) -> Money:
    return Money(amount_minor=to_minor(amount))


# ---------------------------------------------------------------------- goal

GoalMetric = Literal[
    "impressions", "views", "clicks", "engagements", "leads", "signups", "conversions",
    "revenue_minor",
]


class CampaignGoal(BaseModel):
    """What the campaign must move, and by how much. ``revenue_minor`` is in
    minor units of the campaign's currency."""

    model_config = ConfigDict(extra="forbid")
    metric: GoalMetric
    target: StrictInt = Field(gt=0)
    by: date | None = None


# ------------------------------------------------------------------ audience

# The Graph's own bounds (platform apps/events: GraphSearchQuery,
# NeighboursQuery, MAX_DEPTH, MAX_NODES) and its universal kinds.
UNIVERSAL_KINDS = (
    "person", "organization", "agent", "work", "document", "thread", "message",
    "meeting", "run", "file", "claim",
)
URN_PATTERN = re.compile(
    r"^urn:admetos:([a-z][a-z0-9-]*[a-z0-9]):([a-z][a-z0-9_]{0,39}):([A-Za-z0-9._~-]{1,128})$")


class GraphSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str | None = Field(default=None, max_length=200)
    is_: Literal[UNIVERSAL_KINDS] | None = Field(default=None, alias="is")  # type: ignore[valid-type]
    app: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,62}$")
    limit: int = Field(default=20, ge=1, le=50)


class GraphNeighbours(BaseModel):
    model_config = ConfigDict(extra="forbid")
    urn: Annotated[str, Field(max_length=256)]
    depth: int = Field(default=1, ge=1, le=3)
    limit: int = Field(default=50, ge=1, le=200)

    @field_validator("urn")
    @classmethod
    def _urn(cls, v: str) -> str:
        if not URN_PATTERN.match(v):
            raise ValueError("urn:admetos:<app>:<kind>:<id>")
        return v


class AudienceQuery(BaseModel):
    """Exactly one Graph read: a search, or the neighbours of one record."""

    model_config = ConfigDict(extra="forbid")
    search: GraphSearch | None = None
    neighbours: GraphNeighbours | None = None

    @model_validator(mode="after")
    def _one(self) -> AudienceQuery:
        if (self.search is None) == (self.neighbours is None):
            raise ValueError("an audience is one Graph query: search or neighbours")
        if self.search is not None and not (self.search.q or self.search.is_ or self.search.app):
            raise ValueError("a search names q, is or app; an empty search is everyone")
        return self

    def stored(self) -> dict[str, Any]:
        """The query as data, in the Graph's own parameter names."""
        return self.model_dump(by_alias=True, exclude_none=True)


# ------------------------------------------------------------------ channels

CHANNEL = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
MAX_CHANNELS = 12


def normalize_channels(channels: list[str]) -> list[str]:
    """Lowercase names, each once, in the order given. Refuses a name that is
    not a short identifier and more than MAX_CHANNELS."""
    out: list[str] = []
    for c in channels:
        name = c.strip().lower()
        if not CHANNEL.match(name):
            raise ValueError(f"channel {c!r} is not a short lowercase name")
        if name not in out:
            out.append(name)
    if len(out) > MAX_CHANNELS:
        raise ValueError(f"at most {MAX_CHANNELS} channels")
    return out


__all__ = [
    "CURRENCY", "AudienceQuery", "CampaignGoal", "GraphNeighbours", "GraphSearch", "Money",
    "from_minor", "money", "normalize_channels", "to_minor",
]
