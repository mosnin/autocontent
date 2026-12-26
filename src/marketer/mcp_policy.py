"""What each MCP tool does, for the Admetos policy plane, and the scope it needs.

One table, three readers:

  * ``mcp_server.MarketerMCP`` refuses to register a tool that is not here,
    stamps each tool's ``_meta["com.admetos/scopes"]`` and MCP annotations
    from it, and refuses a call whose connection lacks the scope.
  * The app manifest (``web/public/.well-known/admetos-app.json``,
    ``mcp.tools``) declares the same facts to the gateway; a test fails when
    the two disagree, or when a registered tool has no declaration (the
    gateway would treat it as destructive and irreversible).
  * The hosted endpoint (``backend/mcp_endpoint.py``) sets the scopes the
    verified caller holds, which the call check reads.

Effects follow ``@admetos/contracts`` (``POLICY_EFFECTS``):

  * read: changes nothing.
  * write: changes records Marketer holds, and can be changed back.
  * destructive: cannot be undone inside Marketer.
  * external: leaves the org. Here that is spending money (a paid
    generation, ad spend, a stablecoin payment) or posting publicly. Every
    external tool is irreversible by the contract.

``billing`` marks the tools that change how much money the account commits
beyond its prepaid credit (buying credit, ad budgets and activation,
deciding a spend approval): the gateway asks a person to approve those.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

META_SCOPES = "com.admetos/scopes"
READ_SCOPE = "context:read"
WRITE_SCOPE = "context:write"
ALL_SCOPES: frozenset[str] = frozenset({READ_SCOPE, WRITE_SCOPE})

EFFECTS = ("read", "write", "destructive", "external")
AREAS = ("auth", "billing", "secrets")


@dataclass(frozen=True)
class ToolPolicy:
    effect: str
    irreversible: bool = False
    areas: tuple[str, ...] = ()
    # ADR 0031/0032 (contracts ToolPolicyDeclaration): the argument holding
    # the URN of the record the tool acts on, how a call is taken back
    # ("none", "manual" or an inverse call template) and the read tool that
    # shows the record afterwards. Templates map each argument of the other
    # tool to a JSON pointer into this call (/arguments/... or /result/...).
    target: str | None = None
    compensation: str | dict[str, Any] | None = None
    observe: dict[str, Any] | None = None

    @property
    def scopes(self) -> list[str]:
        return [READ_SCOPE] if self.effect == "read" else [WRITE_SCOPE]

    def declaration(self, name: str) -> dict:
        """The manifest's ``mcp.tools`` entry (contracts ToolPolicyDeclaration)."""
        out: dict = {"name": name, "effect": self.effect}
        if self.irreversible and self.effect in ("read", "write"):
            out["irreversible"] = True
        if self.areas:
            out["areas"] = list(self.areas)
        if self.target:
            out["target"] = {"argument": self.target}
        if self.compensation is not None:
            out["compensation"] = self.compensation
        if self.observe is not None:
            out["observe"] = self.observe
        return out


READ = ToolPolicy("read")
WRITE = ToolPolicy("write")
DESTRUCTIVE = ToolPolicy("destructive")
SPEND = ToolPolicy("external")  # spends prepaid credit on a paid provider
POSTS = ToolPolicy("external")  # publishes to the account's socials
MONEY = ToolPolicy("external", areas=("billing",))  # commits new money

def _observe(tool: str, **arguments: str) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments}


TOOL_POLICY: dict[str, ToolPolicy] = {
    # niches
    "list_niches": READ,
    "get_niche": READ,
    "create_niche": WRITE,
    "archive_niche": DESTRUCTIVE,  # no unarchive
    # jobs (short-form video)
    "list_jobs": READ,
    "get_job": READ,
    "job_metrics": READ,
    "enqueue_job": SPEND,
    "retry_job": SPEND,
    "approve_job": POSTS,
    "reject_job": DESTRUCTIVE,  # a rejected video never posts
    # billing
    "billing_balance": READ,
    "billing_checkout": WRITE,  # returns a link; the person pays in a browser
    "x402_config": READ,
    "x402_buy_credits": MONEY,
    # content campaigns
    "list_campaigns": READ,
    "get_campaign": READ,
    "create_campaign": WRITE,
    "start_campaign": SPEND,
    "pause_campaign": WRITE,
    # the campaign object's plan (goal, audience, channels): an overwrite of
    # values the call does not carry, so a person puts them back.
    "update_campaign": replace(
        WRITE, target="campaign_id", compensation="manual",
        observe=_observe("get_campaign", campaign_id="/arguments/campaign_id")),
    "campaign_audience": replace(READ, target="campaign_id"),
    # the Studio: generating is a paid provider call, so external.
    "studio_providers": READ,
    "studio_generate": replace(
        SPEND, compensation="none",
        observe=_observe("get_studio_asset", asset_id="/result/id")),
    "list_studio_assets": READ,
    "get_studio_asset": replace(READ, target="asset_id"),
    "grade_variants": replace(
        WRITE, target="asset_id", compensation="manual",
        observe=_observe("get_studio_asset", asset_id="/arguments/asset_id")),
    "link_asset_post": replace(
        WRITE, target="asset_id", compensation="manual",
        observe=_observe("get_studio_asset", asset_id="/arguments/asset_id")),
    # library, failures
    "list_library": READ,
    "list_failures": READ,
    "replay_failure": SPEND,
    # articles
    "list_articles": READ,
    "get_article": READ,
    "get_article_markdown": READ,
    "generate_article": SPEND,
    "retry_article": SPEND,
    "repurpose_article": SPEND,
    # calendar, brand kit, spend
    "calendar": READ,
    "get_brand_kit": READ,
    "set_brand_kit": WRITE,
    "today_spend": READ,
    "spend_history": READ,
    # connections: each returns a link the person must open
    "connect_ayrshare": WRITE,
    "connect_ad_account": WRITE,
    # ads
    "list_ad_accounts": READ,
    "ads_overview": READ,
    "list_ad_campaigns": READ,
    "get_ad_campaign": READ,
    "create_ad_campaign": WRITE,  # a draft, never on the platform
    "change_ad_budget": MONEY,
    "change_ad_status": MONEY,
    "list_ad_approvals": READ,
    "decide_ad_approval": MONEY,
    # media generation
    "list_video_models": READ,
    "list_image_models": READ,
    "submit_video_generation": SPEND,
    "list_video_generations": READ,
    "get_video_generation": READ,
    "get_generation_asset": READ,
    "retry_video_generation": SPEND,
    # revenue
    "revenue_overview": READ,
    "list_revenue_sources": READ,
    "get_revenue_policy": READ,
    "set_revenue_policy": WRITE,
    "record_revenue_consent": WRITE,
    "list_revenue_consents": READ,
    "record_revenue_touch": WRITE,
    "list_revenue_touches": READ,
    "report_revenue_outcome": WRITE,
    "list_revenue_outcomes": READ,
    "run_revenue_attribution": WRITE,
    "list_revenue_runs": READ,
    "get_revenue_run": READ,
    "list_creative_versions": READ,
    "campaign_opportunities": READ,
    "campaign_retest": READ,
    "campaign_revenue_proof": READ,
    "evaluate_revenue_conversion": WRITE,  # records a decision, sends nothing
    "list_revenue_conversions": READ,
    "approve_revenue_conversion": DESTRUCTIVE,  # an approval is not withdrawn
    "revenue_audit": READ,
    # Admetos research and the tool catalog (ADR 0033): paid from the
    # workspace's Admetos wallet, never Marketer's credit; searching and
    # describing the catalog are free.
    "research_web": SPEND,
    "catalog_search": READ,
    "catalog_describe": READ,
    "catalog_call": SPEND,
}


class UndeclaredTool(RuntimeError):
    pass


def policy(name: str) -> ToolPolicy:
    try:
        return TOOL_POLICY[name]
    except KeyError:
        raise UndeclaredTool(
            f"MCP tool {name!r} has no entry in marketer.mcp_policy.TOOL_POLICY; "
            "declare its effect there and in the manifest's mcp.tools"
        ) from None


def manifest_tools() -> list[dict]:
    """``mcp.tools`` for the manifest, sorted by name."""
    return [TOOL_POLICY[n].declaration(n) for n in sorted(TOOL_POLICY)]


# The scopes the current connection holds. None means the stdio server run
# with the account owner's personal access token: every scope.
granted_scopes: ContextVar[frozenset[str] | None] = ContextVar(
    "marketer_mcp_granted_scopes", default=None
)


def missing_scopes(name: str) -> list[str]:
    granted = granted_scopes.get()
    if granted is None:
        return []
    return [s for s in policy(name).scopes if s not in granted]
