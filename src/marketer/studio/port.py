"""The Studio port: one provider-neutral way to generate an asset.

An adapter makes one kind of asset (image, video, voice or copy) with one
provider. It is configured only when the deployment holds that provider's
key (bring your own key: the operator sets it in the environment, it is
never in code, never logged and never returned). An adapter with no key
answers ``NotConfigured`` and generates nothing: no placeholder image, no
canned copy, no stand-in.

Cost is measured, not assumed: the adapter hands the provider a
``CostMeter`` in place of the job's ``SpendContext``. The provider prices
the call exactly as it always has (``openai_pricing``, ``xai_pricing``,
``elevenlabs_tts.tts_cost``) and logs it; the meter forwards the entry to
the real ledger (caps, prepaid credit) and keeps the sum, which becomes the
asset's cost in integer minor units.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

Kind = Literal["image", "video", "voice", "copy"]
KINDS: tuple[Kind, ...] = ("image", "video", "voice", "copy")


class NotConfigured(Exception):
    """No adapter for this kind (or this provider) holds a key. Safe to show."""


class GenerationRefused(Exception):
    """The request cannot be generated as asked (a video with no frame, say). Safe to show."""


@dataclass(frozen=True)
class GenerationRequest:
    kind: Kind
    prompt: str
    out_dir: Path
    # video: the still the motion starts from (an image asset's file).
    source_image: Path | None = None
    # voice: the provider's voice name or id; empty uses the deployment's default.
    voice: str = ""


@dataclass(frozen=True)
class Generated:
    """What the provider produced, and what it cost to the cent fraction."""

    provider: str
    model: str
    cost_usd: Decimal
    path: Path | None = None
    text: str | None = None


@dataclass
class CostMeter:
    """Stands in for a SpendContext inside one generation: forwards every
    check and every ledger entry to ``inner`` (when there is one) and sums
    what the provider logged."""

    inner: Any = None
    total_usd: Decimal = field(default_factory=lambda: Decimal(0))

    async def ensure_can_spend(self, estimated_usd: Decimal) -> None:
        if self.inner is not None:
            await self.inner.ensure_can_spend(estimated_usd)

    async def log(self, *, provider: str, sku: str, units: Decimal, cost_usd: Decimal) -> None:
        self.total_usd += Decimal(cost_usd)
        if self.inner is not None:
            await self.inner.log(provider=provider, sku=sku, units=units, cost_usd=cost_usd)


class StudioAdapter(Protocol):
    provider: str
    kind: Kind

    def configured(self) -> bool: ...

    def model(self) -> str: ...

    # What one generation of this prompt is expected to cost: the same figure
    # the provider checks before it calls (``ensure_can_spend``). A campaign
    # generation reserves it against the budget until the real cost lands.
    def estimate_usd(self, prompt: str) -> Decimal: ...

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated: ...


__all__ = [
    "KINDS", "CostMeter", "Generated", "GenerationRefused", "GenerationRequest", "Kind",
    "NotConfigured", "StudioAdapter",
]
