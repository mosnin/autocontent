"""Thin async client around the marketer FastAPI backend.

Auth: pass a personal access token (``mkt_...``) explicitly via ``token``
or set ``MARKETER_API_TOKEN`` in the environment. The base URL comes
from ``base_url`` or ``MARKETER_API_BASE_URL``.

Every method returns pydantic models from ``marketer.models``.
"""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

from .articles.models import Article, ArticleStatus
from .models import (
    AyrshareConnectResponse,
    AyrshareConnectStatus,
    Job,
    JobStatus,
    Niche,
    NicheCreatePayload,
    PersonalAccessToken,
    SpendHistory,
    TodaySpend,
)

ENV_BASE_URL = "MARKETER_API_BASE_URL"
ENV_TOKEN = "MARKETER_API_TOKEN"


class MarketerError(Exception):
    """Raised on non-2xx responses from the backend."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"{status_code}: {message}")
        self.status_code = status_code
        self.message = message


def _require(value: str | None, env_var: str, ctor_arg: str) -> str:
    if not value:
        raise RuntimeError(
            f"missing {ctor_arg} (set {env_var} or pass {ctor_arg}= to MarketerClient)"
        )
    return value


class MarketerClient:
    """Async client. Use as a context manager or call ``aclose()`` yourself."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        base = _require(base_url or os.environ.get(ENV_BASE_URL), ENV_BASE_URL, "base_url")
        tok = _require(token or os.environ.get(ENV_TOKEN), ENV_TOKEN, "token")
        self._base_url = base.rstrip("/")
        self._token = tok
        client_kwargs: dict[str, Any] = {
            "base_url": self._base_url,
            "timeout": timeout,
            "headers": {
                "authorization": f"Bearer {self._token}",
                "content-type": "application/json",
                **(headers or {}),
            },
        }
        if transport is not None:
            client_kwargs["transport"] = transport
        self._client = httpx.AsyncClient(**client_kwargs)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "MarketerClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ HTTP

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> httpx.Response:
        resp = await self._client.request(method, path, params=params, json=json)
        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            raise MarketerError(resp.status_code, str(detail))
        return resp

    # ------------------------------------------------------------------ niches

    async def list_niches(self) -> list[Niche]:
        resp = await self._request("GET", "/api/v1/niches")
        return [Niche.model_validate(r) for r in resp.json()]

    async def get_niche(self, niche_id: UUID | str) -> Niche:
        resp = await self._request("GET", f"/api/v1/niches/{niche_id}")
        return Niche.model_validate(resp.json())

    async def create_niche(self, payload: NicheCreatePayload) -> Niche:
        body = payload.model_dump(mode="json")
        resp = await self._request("POST", "/api/v1/niches", json=body)
        return Niche.model_validate(resp.json())

    async def archive_niche(self, niche_id: UUID | str) -> None:
        await self._request("DELETE", f"/api/v1/niches/{niche_id}")

    # ------------------------------------------------------------------ jobs

    async def list_jobs(
        self,
        *,
        status: JobStatus | str | None = None,
        limit: int = 50,
    ) -> list[Job]:
        params: dict[str, Any] = {"limit": limit}
        if status is not None:
            params["status_filter"] = status.value if isinstance(status, JobStatus) else status
        resp = await self._request("GET", "/api/v1/jobs", params=params)
        return [Job.model_validate(r) for r in resp.json()]

    async def get_job(self, job_id: UUID | str) -> Job:
        resp = await self._request("GET", f"/api/v1/jobs/{job_id}")
        return Job.model_validate(resp.json())

    async def enqueue_job(self, *, niche_id: UUID | str, platform: str) -> Job:
        body = {"niche_id": str(niche_id), "platform": platform}
        resp = await self._request("POST", "/api/v1/jobs", json=body)
        return Job.model_validate(resp.json())

    async def retry_job(self, job_id: UUID | str) -> Job:
        resp = await self._request("POST", f"/api/v1/jobs/{job_id}/retry")
        return Job.model_validate(resp.json())

    async def approve_job(self, job_id: UUID | str) -> Job:
        """Operator sign-off on an awaiting_approval job. Spawns scheduling."""
        resp = await self._request("POST", f"/api/v1/jobs/{job_id}/approve")
        return Job.model_validate(resp.json())

    async def reject_job(self, job_id: UUID | str) -> Job:
        """Operator veto — marks the job failed so it never posts."""
        resp = await self._request("POST", f"/api/v1/jobs/{job_id}/reject")
        return Job.model_validate(resp.json())

    async def job_metrics(self, job_id: UUID | str) -> dict:
        resp = await self._request("GET", f"/api/v1/jobs/{job_id}/metrics")
        return resp.json()

    # --------------------------------------------------------------- billing

    async def billing_balance(self) -> dict:
        resp = await self._request("GET", "/api/v1/billing/balance")
        return resp.json()

    async def billing_packs(self) -> dict:
        resp = await self._request("GET", "/api/v1/billing/packs")
        return resp.json()

    async def billing_checkout(self, pack: str) -> dict:
        """Start Stripe Checkout for a pack ('starter'|'creator'|'studio')."""
        resp = await self._request("POST", "/api/v1/billing/checkout", json={"pack": pack})
        return resp.json()

    # --------------------------------------------------------------- campaigns

    async def list_campaigns(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/campaigns")
        return resp.json()

    async def get_campaign(self, campaign_id: UUID | str) -> dict:
        resp = await self._request("GET", f"/api/v1/campaigns/{campaign_id}")
        return resp.json()

    async def create_campaign(self, **fields: object) -> dict:
        resp = await self._request("POST", "/api/v1/campaigns", json=fields)
        return resp.json()

    async def start_campaign(self, campaign_id: UUID | str) -> dict:
        resp = await self._request("POST", f"/api/v1/campaigns/{campaign_id}/start")
        return resp.json()

    async def pause_campaign(self, campaign_id: UUID | str) -> dict:
        resp = await self._request("POST", f"/api/v1/campaigns/{campaign_id}/pause")
        return resp.json()

    async def update_campaign(self, campaign_id: UUID | str, **plan: object) -> dict:
        """Set a campaign's goal, audience or channels (only the ones passed)."""
        resp = await self._request("PATCH", f"/api/v1/campaigns/{campaign_id}", json=plan)
        return resp.json()

    async def campaign_audience(self, campaign_id: UUID | str) -> dict:
        """Run the campaign's audience query on the Admetos Graph."""
        resp = await self._request("GET", f"/api/v1/campaigns/{campaign_id}/audience")
        return resp.json()

    # ----------------------------------------------------------------- studio

    async def studio_providers(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/studio/providers")
        return resp.json()

    async def studio_generate(self, **request: object) -> dict:
        """Generate an image, video, voice or copy asset. Spends credit."""
        resp = await self._request("POST", "/api/v1/studio/assets", json=request)
        return resp.json()

    async def list_studio_assets(
        self, *, campaign_id: UUID | str | None = None, limit: int = 50,
    ) -> list[dict]:
        params: dict[str, Any] = {"limit": limit}
        if campaign_id:
            params["campaign_id"] = str(campaign_id)
        resp = await self._request("GET", "/api/v1/studio/assets", params=params)
        return resp.json()

    async def get_studio_asset(self, asset_id: UUID | str) -> dict:
        """One asset. A ready image, video or voice carries ``media_url``, the
        API path that downloads its bytes (``media_asset_id`` names its
        library row); only this account can fetch it."""
        resp = await self._request("GET", f"/api/v1/studio/assets/{asset_id}")
        return resp.json()

    async def grade_variants(self, asset_id: UUID | str) -> dict:
        resp = await self._request("POST", f"/api/v1/studio/assets/{asset_id}/grade")
        return resp.json()

    async def link_asset_post(self, asset_id: UUID | str, job_id: UUID | str) -> dict:
        resp = await self._request(
            "POST", f"/api/v1/studio/assets/{asset_id}/post", json={"job_id": str(job_id)})
        return resp.json()

    # --------------------------------------------------------------- library

    async def list_library(
        self,
        *,
        kind: str | None = None,
        niche_id: UUID | str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        params: dict[str, Any] = {"limit": limit}
        if kind:
            params["kind"] = kind
        if niche_id is not None:
            params["niche_id"] = str(niche_id)
        resp = await self._request("GET", "/api/v1/library", params=params)
        return resp.json()

    # --------------------------------------------------------------- failures

    async def list_failures(self) -> dict:
        resp = await self._request("GET", "/api/v1/failures")
        return resp.json()

    async def replay_failure(self, kind: str, item_id: UUID | str) -> dict:
        """Re-run a failed job/article/image-post from the inbox."""
        resp = await self._request(
            "POST", f"/api/v1/failures/replay/{kind}/{item_id}"
        )
        return resp.json()

    # --------------------------------------------------------------- articles

    async def list_articles(
        self,
        *,
        status: ArticleStatus | str | None = None,
        niche_id: UUID | str | None = None,
        limit: int = 50,
    ) -> list[Article]:
        params: dict[str, Any] = {"limit": limit}
        if status is not None:
            params["status_filter"] = status.value if isinstance(status, ArticleStatus) else status
        if niche_id is not None:
            params["niche_id"] = str(niche_id)
        resp = await self._request("GET", "/api/v1/articles", params=params)
        return [Article.model_validate(r) for r in resp.json()]

    async def get_article(self, article_id: UUID | str) -> Article:
        resp = await self._request("GET", f"/api/v1/articles/{article_id}")
        return Article.model_validate(resp.json())

    async def get_article_markdown(self, article_id: UUID | str) -> str:
        resp = await self._request("GET", f"/api/v1/articles/{article_id}/markdown")
        return resp.text

    async def generate_article(
        self, *, niche_id: UUID | str, topic: str = ""
    ) -> Article:
        body = {"niche_id": str(niche_id), "topic": topic}
        resp = await self._request("POST", "/api/v1/articles", json=body)
        return Article.model_validate(resp.json())

    async def retry_article(self, article_id: UUID | str) -> Article:
        resp = await self._request("POST", f"/api/v1/articles/{article_id}/retry")
        return Article.model_validate(resp.json())

    async def repurpose_article(
        self, article_id: UUID | str, *, platforms: list[str] | None = None
    ) -> list[dict]:
        """Repurpose a finished article into platform-native social posts.
        Returns a list of {platform, body, hashtags}. Spends (metered to the
        niche cap)."""
        body = {"platforms": platforms or []}
        resp = await self._request(
            "POST", f"/api/v1/articles/{article_id}/social", json=body
        )
        return resp.json().get("snippets", [])

    # ------------------------------------------------------------------ calendar

    async def calendar(self, *, days: int = 30) -> list[dict]:
        """Scheduled videos + article activity for the next `days`. Returns a
        time-ordered list of {kind, id, niche_id, title, status, platform, at}."""
        resp = await self._request("GET", "/api/v1/calendar", params={"days": days})
        return resp.json()

    # ------------------------------------------------------------------ brand kit

    async def get_brand_kit(self) -> dict:
        resp = await self._request("GET", "/api/v1/brand-kit")
        return resp.json()

    async def set_brand_kit(self, **fields: object) -> dict:
        """Upsert the brand kit. Any of: brand_name, tagline, tone_of_voice,
        target_audience, banned_words[], preferred_hashtags[], color_hex."""
        resp = await self._request("PUT", "/api/v1/brand-kit", json=fields)
        return resp.json()

    # ------------------------------------------------------------------ ads

    async def list_ad_accounts(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/ads/accounts")
        return resp.json()

    async def connect_ad_account(self, platform: str) -> dict:
        """Start an OAuth connection for an ad platform ('google_ads' |
        'meta_ads'). Returns {redirect_url, account_id}; the user must open the
        URL to authorize. Raises MarketerError(409) if ads aren't enabled."""
        resp = await self._request(
            "POST", "/api/v1/ads/accounts/connect", json={"platform": platform}
        )
        return resp.json()

    async def ads_overview(self) -> dict:
        resp = await self._request("GET", "/api/v1/ads/overview")
        return resp.json()

    async def list_ad_campaigns(self, *, account_id: str | None = None) -> list[dict]:
        params = {"account_id": account_id} if account_id else None
        resp = await self._request("GET", "/api/v1/ads/campaigns", params=params)
        return resp.json()

    async def get_ad_campaign(self, campaign_id: str) -> dict:
        resp = await self._request("GET", f"/api/v1/ads/campaigns/{campaign_id}")
        return resp.json()

    async def create_ad_campaign(
        self,
        *,
        ad_account_id: str,
        name: str,
        objective: str = "",
        daily_budget_usd: str | None = None,
    ) -> dict:
        """Create a DRAFT campaign — no spend until activated. Cheap."""
        body = {
            "ad_account_id": ad_account_id, "name": name, "objective": objective,
            "daily_budget_usd": daily_budget_usd,
        }
        resp = await self._request("POST", "/api/v1/ads/campaigns", json=body)
        return resp.json()

    async def change_ad_budget(self, campaign_id: str, daily_budget_usd: str) -> dict:
        """Change a campaign's daily budget. Goes through the fail-closed spend
        guard: may return {status:'pending_approval'} for large deltas, or raise
        MarketerError(402) if denied (cap/kill-switch)."""
        resp = await self._request(
            "POST", f"/api/v1/ads/campaigns/{campaign_id}/budget",
            json={"daily_budget_usd": daily_budget_usd},
        )
        return resp.json()

    async def change_ad_status(self, campaign_id: str, status: str) -> dict:
        """Activate / pause / end a campaign ('active'|'paused'|'ended')."""
        resp = await self._request(
            "POST", f"/api/v1/ads/campaigns/{campaign_id}/status",
            json={"status": status},
        )
        return resp.json()

    async def list_ad_approvals(self, *, status: str | None = None) -> list[dict]:
        params = {"status_filter": status} if status else None
        resp = await self._request("GET", "/api/v1/ads/approvals", params=params)
        return resp.json()

    async def decide_ad_approval(self, approval_id: str, decision: str) -> dict:
        """Approve or reject a pending spend change ('approved'|'rejected')."""
        resp = await self._request(
            "POST", f"/api/v1/ads/approvals/{approval_id}/decide",
            json={"decision": decision},
        )
        return resp.json()

    # ------------------------------------------------------------------ revenue
    # The revenue-proof product. Money is integer minor units (cents) plus a
    # currency; subjects are opaque handles (a person URN or sha256:<hex>),
    # never a raw email or phone number.

    # ---------------------------------------------- research (Admetos ADR 0033)

    async def research_search(
        self, objective: str, queries: list[str], *, mode: str = "advanced", max_results: int = 10,
    ) -> dict:
        """Web research with sources and a receipt, paid from the Admetos wallet."""
        resp = await self._request("POST", "/api/v1/research/search", json={
            "objective": objective, "queries": queries, "mode": mode, "max_results": max_results})
        return resp.json()

    async def catalog_search(self, query: str, limit: int = 10) -> dict:
        resp = await self._request("GET", "/api/v1/research/catalog/search", params={"q": query, "limit": limit})
        return resp.json()

    async def catalog_describe(self, tool: str) -> dict:
        resp = await self._request("GET", f"/api/v1/research/catalog/tools/{quote(tool, safe='')}")
        return resp.json()

    async def catalog_call(
        self, tool: str, arguments: dict[str, Any] | None = None, *, max_cost_micros: int | None = None,
    ) -> dict:
        body: dict[str, Any] = {"tool": tool, "arguments": arguments or {}}
        if max_cost_micros is not None:
            body["max_cost_micros"] = max_cost_micros
        resp = await self._request("POST", "/api/v1/research/catalog/call", json=body)
        return resp.json()

    async def revenue_overview(self) -> dict:
        """Proven revenue by campaign from the latest attribution run, ledger
        sizes, sources and policy. Cheap, read-only."""
        resp = await self._request("GET", "/api/v1/revenue/overview")
        return resp.json()

    async def list_revenue_sources(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/revenue/sources")
        return resp.json()

    async def get_revenue_policy(self) -> dict:
        resp = await self._request("GET", "/api/v1/revenue/policy")
        return resp.json()

    async def set_revenue_policy(self, **fields: object) -> dict:
        """Any of: deliveries_enabled (the kill switch), require_approval,
        require_signed_source, min_outcomes_for_proof, attribution_model
        ('last_eligible_touch'|'first_eligible_touch'), window_days. Audited."""
        resp = await self._request("PATCH", "/api/v1/revenue/policy", json=fields)
        return resp.json()

    async def record_revenue_consent(
        self, *, subject: str, purpose: str, state: str, policy_version: str,
        captured_at: str | None = None,
    ) -> dict:
        """Append a consent record. purpose: 'attribution'|'conversion_feedback';
        state: 'granted'|'denied'|'revoked'."""
        body = {"subject": subject, "purpose": purpose, "state": state,
                "policy_version": policy_version}
        if captured_at:
            body["captured_at"] = captured_at
        resp = await self._request("POST", "/api/v1/revenue/consents", json=body)
        return resp.json()

    async def list_revenue_consents(self, *, subject: str | None = None) -> list[dict]:
        params = {"subject": subject} if subject else None
        resp = await self._request("GET", "/api/v1/revenue/consents", params=params)
        return resp.json()

    async def record_revenue_touch(
        self, *, subject: str, campaign_urn: str, idempotency_key: str,
        occurred_at: str | None = None, fields: dict | None = None,
    ) -> dict:
        """Record a consented touch on urn:admetos:marketer:<ad_campaign|article|
        video|campaign>:<id>. Raises MarketerError(409) without attribution
        consent in force."""
        body: dict = {"subject": subject, "campaign_urn": campaign_urn,
                      "idempotency_key": idempotency_key, "fields": fields or {}}
        if occurred_at:
            body["occurred_at"] = occurred_at
        resp = await self._request("POST", "/api/v1/revenue/touches", json=body)
        return resp.json()

    async def list_revenue_touches(self, *, campaign_urn: str | None = None) -> list[dict]:
        params = {"campaign_urn": campaign_urn} if campaign_urn else None
        resp = await self._request("GET", "/api/v1/revenue/touches", params=params)
        return resp.json()

    async def report_revenue_outcome(
        self, *, source_ref: str, state: str, value_minor: int, idempotency_key: str,
        subject: str | None = None, currency: str = "USD", closed_at: str | None = None,
        title: str | None = None,
    ) -> dict:
        """Report a deal's state (open|won|lost) by its URN in the system that
        owns it. Recorded as api_reported."""
        body: dict = {"source_ref": source_ref, "state": state, "value_minor": value_minor,
                      "currency": currency, "idempotency_key": idempotency_key,
                      "subject": subject}
        if closed_at:
            body["closed_at"] = closed_at
        if title:
            body["title"] = title
        resp = await self._request("POST", "/api/v1/revenue/outcomes", json=body)
        return resp.json()

    async def list_revenue_outcomes(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/revenue/outcomes")
        return resp.json()

    async def run_revenue_attribution(self, *, as_of: str | None = None) -> dict:
        """Run descriptive attribution over the current ledgers and keep it."""
        body = {"as_of": as_of} if as_of else {}
        resp = await self._request("POST", "/api/v1/revenue/runs", json=body)
        return resp.json()

    async def list_revenue_runs(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/revenue/runs")
        return resp.json()

    async def get_revenue_run(self, run_id: str) -> dict:
        """One run with every outcome's evidence chain and a reconciliation."""
        resp = await self._request("GET", f"/api/v1/revenue/runs/{run_id}")
        return resp.json()

    async def list_creative_versions(self) -> list[dict]:
        """List immutable versions of paid creative for attribution."""
        response = await self._request("GET", "/api/v1/revenue/variants")
        return response.json()

    async def campaign_opportunities(self, campaign_id: str) -> dict:
        """Read qualified opportunities, objections and descriptive booking evidence. No spend is authorized."""
        campaign_id = str(UUID(campaign_id))
        response = await self._request("GET", f"/api/v1/revenue/opportunities/{campaign_id}")
        return response.json()

    async def campaign_retest(self, campaign_id: str) -> dict:
        """Read the registered comparison and its observation windows. This is not a causal estimate."""
        campaign_id = str(UUID(campaign_id))
        response = await self._request("GET", f"/api/v1/revenue/experiments/{campaign_id}")
        return response.json()

    async def campaign_revenue_proof(self, campaign_urn: str) -> dict:
        """What closed revenue stands behind one campaign, with its spend.
        Read before proposing a budget increase."""
        resp = await self._request(
            "GET", "/api/v1/revenue/proof", params={"campaign_urn": campaign_urn})
        return resp.json()

    async def evaluate_revenue_conversion(self, outcome_id: str, destination: str) -> dict:
        """Policy decision for sending a closed deal back to 'google_ads' or
        'meta_ads' as an offline conversion. Sends nothing."""
        resp = await self._request(
            "POST", "/api/v1/revenue/conversions",
            json={"outcome_id": outcome_id, "destination": destination},
        )
        return resp.json()

    async def list_revenue_conversions(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/revenue/conversions")
        return resp.json()

    async def approve_revenue_conversion(self, conversion_id: str) -> dict:
        """Approve a previewed conversion. Re-checks the policy; raises
        MarketerError(409) with the reasons when it is now blocked."""
        resp = await self._request(
            "POST", f"/api/v1/revenue/conversions/{conversion_id}/approve")
        return resp.json()

    async def revenue_audit(self) -> list[dict]:
        resp = await self._request("GET", "/api/v1/revenue/audit")
        return resp.json()

    # ------------------------------------------------------------------ x402

    async def x402_config(self) -> dict:
        """Discover whether x402 credit top-ups are available + the accepted
        network/asset/bounds. Cheap, read-only."""
        resp = await self._request("GET", "/api/v1/x402/config")
        return resp.json()

    async def x402_buy_credits(
        self, amount_usd: str, *, payment_header: str | None = None
    ) -> dict:
        """Fund prepaid credit over HTTP 402.

        Call once WITHOUT payment_header to receive
        ``{status:'payment_required', requirements:{...}}`` — the 402 envelope
        your wallet must satisfy. Sign it and call again WITH the base64
        X-PAYMENT header to settle and credit; returns
        ``{status:'credited', ...}`` on success."""
        headers = {"X-PAYMENT": payment_header} if payment_header else {}
        resp = await self._client.request(
            "POST", "/api/v1/x402/credits",
            params={"amount_usd": str(amount_usd)}, headers=headers,
        )
        if resp.status_code == 402:
            return {"status": "payment_required", "requirements": resp.json()}
        if resp.status_code >= 400:
            raise MarketerError(resp.status_code, resp.text)
        return {
            "status": "credited",
            "payment_response": resp.headers.get("x-payment-response"),
            **resp.json(),
        }

    # ------------------------------------------------------------------ spend

    async def today_spend(self) -> TodaySpend:
        resp = await self._request("GET", "/api/v1/spend/today")
        return TodaySpend.model_validate(resp.json())

    async def spend_history(
        self,
        *,
        days: int = 30,
        niche_id: UUID | str | None = None,
    ) -> SpendHistory:
        params: dict[str, Any] = {"days": days}
        if niche_id is not None:
            params["niche_id"] = str(niche_id)
        resp = await self._request("GET", "/api/v1/spend/history", params=params)
        return SpendHistory.model_validate(resp.json())

    # ------------------------------------------------------------------ connect

    async def connect_ayrshare(self) -> AyrshareConnectResponse:
        resp = await self._request("POST", "/api/v1/connect/ayrshare")
        return AyrshareConnectResponse.model_validate(resp.json())

    async def ayrshare_status(self) -> AyrshareConnectStatus:
        resp = await self._request("GET", "/api/v1/connect/ayrshare/status")
        return AyrshareConnectStatus.model_validate(resp.json())

    # ------------------------------------------------------------------ tokens

    async def list_tokens(self) -> list[PersonalAccessToken]:
        resp = await self._request("GET", "/api/v1/tokens")
        return [PersonalAccessToken.model_validate(r) for r in resp.json()]

    async def create_token(
        self,
        *,
        name: str,
        expires_in_days: int | None = None,
    ) -> tuple[PersonalAccessToken, str]:
        body: dict[str, Any] = {"name": name}
        if expires_in_days is not None:
            body["expires_in_days"] = expires_in_days
        resp = await self._request("POST", "/api/v1/tokens", json=body)
        data = resp.json()
        return PersonalAccessToken.model_validate(data["info"]), data["token"]

    async def revoke_token(self, token_id: UUID | str) -> None:
        await self._request("DELETE", f"/api/v1/tokens/{token_id}")
