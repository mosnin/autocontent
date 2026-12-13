"""MCP tools for the campaign object's plan and the Studio.

Same constraints as the rest of the server: this module only binds tools on
the one FastMCP instance, every call goes through the caller's
``MarketerClient``, and every rule (tenancy, budget, billing, which
providers are configured) is enforced by the HTTP API, not here.

Tools that name a record (``campaign_id``, ``asset_id``) take its id or its
Admetos URN (``urn:admetos:marketer:campaign:<id>``): the manifest declares
those arguments as each tool's target, and the gateway may send either.
Results are objects, so the gateway can read ``/result/id`` from them.
"""
from __future__ import annotations

from typing import Any, Callable

from ..sdk import MarketerClient

ClientFactory = Callable[[], MarketerClient]
PREFIX = "urn:admetos:marketer:"


def local_id(value: str, kind: str) -> str:
    """A record's own id from its id or its Marketer URN of the right kind."""
    value = value.strip()
    if not value.startswith("urn:"):
        return value
    want = f"{PREFIX}{kind}:"
    if not value.startswith(want) or len(value) == len(want):
        raise ValueError(f"expected an id or a {want}<id> URN")
    return value[len(want):]


def register(mcp: Any, client_factory: ClientFactory) -> None:
    @mcp.tool(description=(
        "Set a content campaign's plan. goal: {metric, target, by?} where metric is one of "
        "impressions, views, clicks, engagements, leads, signups, conversions, revenue_minor "
        "and target a whole number (money in minor units). audience: one Admetos Graph query, "
        "{search: {q?, is?, app?, limit?}} or {neighbours: {urn, depth?, limit?}}. channels: "
        "short lowercase names. Only what you pass changes. No spend."
    ))
    async def update_campaign(
        campaign_id: str, goal: dict[str, Any] | None = None,
        audience: dict[str, Any] | None = None, channels: list[str] | None = None,
    ) -> dict[str, Any]:
        plan = {k: v for k, v in {"goal": goal, "audience": audience, "channels": channels}.items()
                if v is not None}
        async with client_factory() as c:
            return await c.update_campaign(local_id(campaign_id, "campaign"), **plan)

    @mcp.tool(description=(
        "Run a campaign's audience query on the Admetos Graph and return what the Graph holds "
        "now. Fails plainly when the Graph is not configured or the campaign has no audience. "
        "Read-only."
    ))
    async def campaign_audience(campaign_id: str) -> dict[str, Any]:
        async with client_factory() as c:
            return await c.campaign_audience(local_id(campaign_id, "campaign"))

    @mcp.tool(description=(
        "List the Studio's providers by kind (image, video, voice, copy) and whether this "
        "deployment has each one's key. A kind with nothing configured cannot be generated. "
        "Read-only."
    ))
    async def studio_providers() -> dict[str, Any]:
        async with client_factory() as c:
            return {"providers": await c.studio_providers()}

    @mcp.tool(description=(
        "Generate one asset in the Studio: kind image, video, voice or copy, from a prompt. "
        "SPENDS prepaid credit on a paid provider; confirm with the user. A video needs "
        "source_asset_id, a ready image asset. campaign_id files it as the campaign's creative "
        "(refused once the campaign has spent its budget); variant_of makes it a variant of "
        "another asset of the same kind. Returns at once with status generating; read it back "
        "with get_studio_asset. The asset records its prompt, model, provider and cost in "
        "integer minor units."
    ))
    async def studio_generate(
        kind: str, prompt: str, campaign_id: str | None = None, variant_of: str | None = None,
        source_asset_id: str | None = None, provider: str | None = None, voice: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"kind": kind, "prompt": prompt}
        if campaign_id:
            body["campaign_id"] = local_id(campaign_id, "campaign")
        if variant_of:
            body["variant_of"] = local_id(variant_of, "asset")
        if source_asset_id:
            body["source_asset_id"] = local_id(source_asset_id, "asset")
        if provider:
            body["provider"] = provider
        if voice:
            body["voice"] = voice
        async with client_factory() as c:
            return await c.studio_generate(**body)

    @mcp.tool(description=(
        "List Studio assets, newest first, optionally one campaign's. Read-only."
    ))
    async def list_studio_assets(campaign_id: str | None = None, limit: int = 50) -> dict[str, Any]:
        async with client_factory() as c:
            return {"assets": await c.list_studio_assets(
                campaign_id=local_id(campaign_id, "campaign") if campaign_id else None,
                limit=limit)}

    @mcp.tool(description=(
        "Fetch one Studio asset: status, prompt, model, provider, cost in minor units, the copy "
        "for a copy asset, media_url (the API path that downloads a ready image, video or "
        "voice, for this account only), and its family's readings (each variant's exposures and responses "
        "from the posted video that used it). Read-only."
    ))
    async def get_studio_asset(asset_id: str) -> dict[str, Any]:
        async with client_factory() as c:
            return await c.get_studio_asset(local_id(asset_id, "asset"))

    @mcp.tool(description=(
        "Grade an asset's variants and store each verdict: winning, losing or undecided. Only "
        "recorded numbers decide; a variant under the minimum sample stays undecided. No spend."
    ))
    async def grade_variants(asset_id: str) -> dict[str, Any]:
        async with client_factory() as c:
            return await c.grade_variants(local_id(asset_id, "asset"))

    @mcp.tool(description=(
        "Record that a posted video (job_id) used this ready asset. Its post metrics then "
        "measure the asset, and the first link publishes asset.published. No spend."
    ))
    async def link_asset_post(asset_id: str, job_id: str) -> dict[str, Any]:
        async with client_factory() as c:
            return await c.link_asset_post(local_id(asset_id, "asset"), job_id)


__all__ = ["local_id", "register"]
