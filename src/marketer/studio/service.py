"""Generate through the Studio port and record what it made.

``submit`` checks the request and writes the asset row (status generating)
before any provider is called; the API then hands the row to a worker, which
calls ``run``. ``run`` builds the job's ``SpendContext`` against the asset
(so the provider's ledger entries carry ``studio_asset_id`` and roll up to
the campaign), generates through the adapter, and finishes the row with the
measured cost in integer minor units, or fails it with the spend so far.

Nothing here invents output. With no adapter configured for the kind,
``submit`` raises ``NotConfigured`` and writes nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from ..campaign_plan import to_minor
from ..config import settings
from ..repos import campaigns as campaigns_repo
from ..repos import studio_assets as repo
from . import adapters as studio_adapters
from .port import CostMeter, GenerationRefused, GenerationRequest, Kind, StudioAdapter

log = logging.getLogger(__name__)

MAX_PROMPT_CHARS = 4000


class StudioNotFound(Exception):
    """A campaign, base asset or source asset that is not this account's."""


class BudgetSpent(Exception):
    """The campaign has spent its budget. Safe to show."""


SpendFactory = Callable[[str, UUID], Awaitable[Any]]


async def _default_spend(user_id: str, asset_id: UUID) -> Any:
    from ..services.spend_context import default_context

    return await default_context(user_id=user_id, niche_id=None, job_id=None,
                                 studio_asset_id=asset_id)


async def submit(
    *, user_id: str, kind: Kind, prompt: str, provider: str | None = None,
    campaign_id: UUID | None = None, variant_of: UUID | None = None,
    source_asset_id: UUID | None = None, voice: str = "",
    adapters: tuple[StudioAdapter, ...] | None = None,
) -> dict[str, Any]:
    prompt = prompt.strip()
    if not prompt:
        raise GenerationRefused("a prompt is required")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise GenerationRefused(f"a prompt is at most {MAX_PROMPT_CHARS} characters")
    adapter = studio_adapters.adapter_for(kind, provider, adapters)
    if campaign_id is not None:
        campaign = await campaigns_repo.get(campaign_id, user_id=user_id)
        if campaign is None:
            raise StudioNotFound("campaign not found")
        if campaign.status == "completed":
            raise GenerationRefused("a completed campaign takes no new creative")
        spent = await campaigns_repo.spent_usd(campaign_id, user_id=user_id)
        if to_minor(spent) >= to_minor(campaign.budget_usd):
            raise BudgetSpent("this campaign has spent its budget")
    params: dict[str, Any] = {}
    if kind == "video":
        if source_asset_id is None:
            raise GenerationRefused("a video starts from a still: pass source_asset_id (an image asset)")
        source = await repo.get(source_asset_id, user_id=user_id)
        if source is None:
            raise StudioNotFound("source asset not found")
        if source["kind"] != "image" or source["status"] != "ready" or not source["output_path"]:
            raise GenerationRefused("the source must be a ready image asset")
        params["source_asset_id"] = str(source_asset_id)
    if voice:
        params["voice"] = voice[:64]
    row = await repo.start(
        user_id=user_id, kind=kind, provider=adapter.provider, model=adapter.model(),
        prompt=prompt, campaign_id=campaign_id, variant_of=variant_of, params=params,
    )
    if row is None:
        raise StudioNotFound("campaign or base asset not found")
    return row


def _out_dir(user_id: str, asset_id: UUID) -> Path:
    d = Path(settings.artifacts_dir) / user_id / "studio" / str(asset_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


async def run(
    *, user_id: str, asset_id: UUID, adapters: tuple[StudioAdapter, ...] | None = None,
    spend_factory: SpendFactory | None = None, out_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Generate a submitted asset. Returns the finished row, or None when
    there is nothing to run (no such asset, or it is not generating)."""
    row = await repo.get(asset_id, user_id=user_id)
    if row is None or row["status"] != "generating":
        return None
    meter = CostMeter()
    try:
        adapter = studio_adapters.adapter_for(row["kind"], row["provider"], adapters)
        source_image: Path | None = None
        src_id = (row.get("params") or {}).get("source_asset_id")
        if src_id:
            src = await repo.get(UUID(src_id), user_id=user_id)
            if src is None or not src.get("output_path"):
                raise GenerationRefused("the source image is gone")
            source_image = Path(src["output_path"])
        meter.inner = await (spend_factory or _default_spend)(user_id, asset_id)
        made = await adapter.generate(
            GenerationRequest(kind=row["kind"], prompt=row["prompt"],
                              out_dir=out_dir or _out_dir(user_id, asset_id),
                              source_image=source_image,
                              voice=(row.get("params") or {}).get("voice", "")),
            meter,
        )
    except Exception as e:  # noqa: BLE001 - every failure ends the row, with its spend
        reason = str(e) if isinstance(e, (GenerationRefused, studio_adapters.NotConfigured)) \
            else f"generation failed: {type(e).__name__}"
        await repo.fail(asset_id, user_id=user_id, error=reason, cost_minor=to_minor(meter.total_usd))
        log.warning("studio: asset %s failed: %s", asset_id, type(e).__name__)
        return await repo.get(asset_id, user_id=user_id)
    return await repo.finish(
        asset_id, user_id=user_id, cost_minor=to_minor(made.cost_usd),
        output_path=str(made.path) if made.path else None, output_text=made.text,
    )


__all__ = ["MAX_PROMPT_CHARS", "BudgetSpent", "StudioNotFound", "run", "submit"]
