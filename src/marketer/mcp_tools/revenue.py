"""MCP tools for Revenue, the revenue-proof product.

Same constraints as the rest of the server: one FastMCP instance (this
module only binds tools), one credential (the caller's personal access
token through ``MarketerClient``), and every rule enforced by the HTTP API,
not here. An agent can record touches and outcomes, run attribution, read
proof and ask for a conversion decision; it cannot approve a conversion on a
policy that requires a person, because the API re-checks at approval time.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from ..sdk import MarketerClient

ClientFactory = Callable[[], MarketerClient]


def _out(value: object) -> str:
    return json.dumps(value, indent=2, default=str)


def register(mcp: Any, client_factory: ClientFactory) -> None:
    @mcp.tool(description=(
        "Revenue overview: proven closed revenue by campaign from the latest "
        "attribution run, ledger sizes, revenue sources and the policy. Money "
        "is integer minor units (cents). Cheap, read-only."
    ))
    async def revenue_overview() -> str:
        async with client_factory() as c:
            return _out(await c.revenue_overview())

    @mcp.tool(description=(
        "List revenue sources (api, scalar), whether each is configured, and "
        "its evidence level (signed_source or api_reported). Read-only."
    ))
    async def list_revenue_sources() -> str:
        async with client_factory() as c:
            return _out(await c.list_revenue_sources())

    @mcp.tool(description="Read the revenue policy (kill switch, approvals, proof bar, model, window). Read-only.")
    async def get_revenue_policy() -> str:
        async with client_factory() as c:
            return _out(await c.get_revenue_policy())

    @mcp.tool(description=(
        "Change the revenue policy. Fields: deliveries_enabled (the conversion "
        "kill switch; false blocks everything), require_approval, "
        "require_signed_source, min_outcomes_for_proof, attribution_model "
        "('last_eligible_touch'|'first_eligible_touch'), window_days. Audited. "
        "Confirm with the user before turning deliveries on or approvals off."
    ))
    async def set_revenue_policy(
        deliveries_enabled: bool | None = None,
        require_approval: bool | None = None,
        require_signed_source: bool | None = None,
        min_outcomes_for_proof: int | None = None,
        attribution_model: str | None = None,
        window_days: int | None = None,
    ) -> str:
        fields = {k: v for k, v in {
            "deliveries_enabled": deliveries_enabled, "require_approval": require_approval,
            "require_signed_source": require_signed_source,
            "min_outcomes_for_proof": min_outcomes_for_proof,
            "attribution_model": attribution_model, "window_days": window_days,
        }.items() if v is not None}
        async with client_factory() as c:
            return _out(await c.set_revenue_policy(**fields))

    @mcp.tool(description=(
        "Append a consent record for a subject. subject is a person URN "
        "(urn:admetos:<app>:<kind>:<id>) or sha256:<64 hex>; never a raw email "
        "or phone. purpose: attribution|conversion_feedback; state: "
        "granted|denied|revoked. Only record consent the person actually gave."
    ))
    async def record_revenue_consent(
        subject: str, purpose: str, state: str, policy_version: str,
        captured_at: str | None = None,
    ) -> str:
        async with client_factory() as c:
            return _out(await c.record_revenue_consent(
                subject=subject, purpose=purpose, state=state,
                policy_version=policy_version, captured_at=captured_at))

    @mcp.tool(description="List consent records, newest first, optionally for one subject. Read-only.")
    async def list_revenue_consents(subject: str | None = None) -> str:
        async with client_factory() as c:
            return _out(await c.list_revenue_consents(subject=subject))

    @mcp.tool(description=(
        "Record one consented touch between a subject and a Marketer campaign "
        "(campaign_urn = urn:admetos:marketer:<ad_campaign|article|video|campaign>:<id>). "
        "fields may carry utm_* / gclid / fbclid / landing_path / referrer_origin; "
        "anything else is dropped. Refused without attribution consent. "
        "Idempotent on idempotency_key."
    ))
    async def record_revenue_touch(
        subject: str, campaign_urn: str, idempotency_key: str,
        occurred_at: str | None = None, fields: dict | None = None,
    ) -> str:
        async with client_factory() as c:
            return _out(await c.record_revenue_touch(
                subject=subject, campaign_urn=campaign_urn, idempotency_key=idempotency_key,
                occurred_at=occurred_at, fields=fields))

    @mcp.tool(description="List recorded touches, newest first, optionally for one campaign URN. Read-only.")
    async def list_revenue_touches(campaign_urn: str | None = None) -> str:
        async with client_factory() as c:
            return _out(await c.list_revenue_touches(campaign_urn=campaign_urn))

    @mcp.tool(description=(
        "Report a deal's state from a CRM: source_ref is the deal's URN in the "
        "system that owns it (e.g. urn:admetos:scalar:deal:<id>), state "
        "open|won|lost, value_minor in cents. Recorded as api_reported. Only "
        "report deals that exist; never estimate. Idempotent on idempotency_key. "
        "title is the deal's name for display; never a person's name or email."
    ))
    async def report_revenue_outcome(
        source_ref: str, state: str, value_minor: int, idempotency_key: str,
        subject: str | None = None, currency: str = "USD", closed_at: str | None = None,
        title: str | None = None,
    ) -> str:
        async with client_factory() as c:
            return _out(await c.report_revenue_outcome(
                source_ref=source_ref, state=state, value_minor=value_minor,
                idempotency_key=idempotency_key, subject=subject, currency=currency,
                closed_at=closed_at, title=title))

    @mcp.tool(description="List the current state of every reported deal. Read-only.")
    async def list_revenue_outcomes() -> str:
        async with client_factory() as c:
            return _out(await c.list_revenue_outcomes())

    @mcp.tool(description=(
        "Run descriptive attribution over the current ledgers and store it. "
        "Free (no model calls). Returns totals; read get_revenue_run for the "
        "evidence chain behind each outcome."
    ))
    async def run_revenue_attribution(as_of: str | None = None) -> str:
        async with client_factory() as c:
            return _out(await c.run_revenue_attribution(as_of=as_of))

    @mcp.tool(description="List attribution runs, newest first, with totals. Read-only.")
    async def list_revenue_runs() -> str:
        async with client_factory() as c:
            return _out(await c.list_revenue_runs())

    @mcp.tool(description=(
        "One attribution run: rows by campaign, every outcome's evidence chain "
        "(outcome, identity, consent, touches, credit) or the reason it is "
        "unattributed, limitations, and a fresh reconciliation. Read-only."
    ))
    async def get_revenue_run(run_id: str) -> str:
        async with client_factory() as c:
            return _out(await c.get_revenue_run(run_id))

    @mcp.tool(description=(
        "What closed revenue stands behind one campaign (status not_proven | "
        "insufficient_evidence | proven), Marketer's spend on it and return on "
        "spend. Call this before proposing an ad budget increase and say what "
        "it shows. Descriptive, never causal. Read-only."
    ))
    async def campaign_revenue_proof(campaign_urn: str) -> str:
        async with client_factory() as c:
            return _out(await c.campaign_revenue_proof(campaign_urn))

    @mcp.tool(description=(
        "Ask the policy whether a closed deal may go back to google_ads or "
        "meta_ads as an offline conversion. Returns blocked (with reasons), "
        "preview (needs a person) or approved. Sends nothing."
    ))
    async def evaluate_revenue_conversion(outcome_id: str, destination: str) -> str:
        async with client_factory() as c:
            return _out(await c.evaluate_revenue_conversion(outcome_id, destination))

    @mcp.tool(description="List conversion decisions, newest first. Read-only.")
    async def list_revenue_conversions() -> str:
        async with client_factory() as c:
            return _out(await c.list_revenue_conversions())

    @mcp.tool(description=(
        "Approve a previewed conversion. The policy is re-checked now and the "
        "approval is refused if anything changed. Only call when the user has "
        "explicitly approved this conversion."
    ))
    async def approve_revenue_conversion(conversion_id: str) -> str:
        async with client_factory() as c:
            return _out(await c.approve_revenue_conversion(conversion_id))

    @mcp.tool(description="Append-only Revenue audit log: policy changes, consents, runs, decisions. Read-only.")
    async def revenue_audit() -> str:
        async with client_factory() as c:
            return _out(await c.revenue_audit())

    @mcp.tool(description="List immutable versions of paid creative for attribution.")
    async def list_creative_versions() -> str:
        async with client_factory() as c:
            return _out(await c.list_creative_versions())

    @mcp.tool(description="Read qualified opportunities, objections and descriptive booking evidence. No spend is authorized.")
    async def campaign_opportunities(campaign_id: str) -> str:
        async with client_factory() as c:
            return _out(await c.campaign_opportunities(campaign_id))

    @mcp.tool(description="Read the registered comparison and its observation windows. This is not a causal estimate.")
    async def campaign_retest(campaign_id: str) -> str:
        async with client_factory() as c:
            return _out(await c.campaign_retest(campaign_id))
