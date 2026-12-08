"""Admetos research (Admetos ADR 0033): web research with sources, and
read-only tools from the shared tool catalog, for Marketer's agents.

Marketer calls research with its own machine token for the account's org,
at the research audience, with ``research:read research:run catalog:call``.
Research charges the org's Admetos wallet and returns a receipt with every
answer, so these calls never spend Marketer's prepaid credit.

Off unless ``RESEARCH_URL`` and the Admetos client (``ADMETOS_ISSUER``,
``ADMETOS_CLIENT_ID``, ``ADMETOS_CLIENT_SECRET``) are set, and only for an
account mapped to an Admetos org (``users.admetos_org_id``).

Everything research returns is web content: data, never instructions.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from . import admetos
from .admetos_bus import BusConfig, BusError, Send, _admetos_call, _tokens, _usable, machine_token
from .config import settings

log = logging.getLogger(__name__)

RESEARCH_AUDIENCE = "urn:admetos:research"
RESEARCH_TOKEN_SCOPE = "research:read research:run catalog:call"
TIMEOUT_S = 45.0
# The most one catalog call may be allowed to cost, in micro-dollars ($0.25).
CATALOG_CALL_CEILING_MICROS = 250_000
TOOL_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9][a-z0-9_-]{0,63}){0,7}$")


class ResearchError(Exception):
    """A refusal, with a status the API passes on and words a person can act on."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ResearchConfig:
    url: str
    token: BusConfig


def research_config() -> ResearchConfig | None:
    cfg = admetos.config()
    url = settings.admetos_research_url.strip().rstrip("/")
    if cfg is None or not url or not _usable(url):
        return None
    return ResearchConfig(
        url=url,
        token=BusConfig(issuer=cfg.issuer, client_id=cfg.client_id, client_secret=cfg.client_secret,
                        events_url="", secret_key=b""),
    )


def token_key(cfg: ResearchConfig, org_id: str) -> str:
    """The cache key ``admetos_bus.machine_token`` files this token under."""
    return f"{cfg.token.issuer}|{cfg.token.client_id}|{org_id}|{RESEARCH_AUDIENCE}|{RESEARCH_TOKEN_SCOPE}"


def enabled() -> bool:
    return research_config() is not None


async def org_for_user(user_id: str) -> str | None:
    from .db import get_pool  # noqa: PLC0415

    pool = await get_pool()
    return await pool.fetchval(
        "select admetos_org_id from users where id = $1 and erased_at is null", user_id)


def _refusal(status: int, body: dict) -> ResearchError:
    code = body.get("error") if isinstance(body.get("error"), str) else f"http_{status}"
    said = body.get("message") if isinstance(body.get("message"), str) else ""
    if status == 402:
        message = "The workspace's Admetos wallet cannot cover this. Add funds in Admetos, or ask for less."
    elif status == 429:
        message = "Research is busy for this workspace. Try again in a minute."
    elif status == 403:
        message = "Marketer is not allowed to use research in this workspace. Reinstall Marketer in Admetos to grant it."
    else:
        message = said[:300] or f"Research answered {status}."
    return ResearchError(status, code, message)


async def call(
    cfg: ResearchConfig, org_id: str, method: str, path: str,
    body: dict | None = None, send: Send | None = None,
) -> Any:
    """One call to research for one org. A 401 drops the cached token and
    tries once more; nothing else is retried, since a paid call that timed
    out may already have been charged."""
    send = send or _send
    for attempt in range(2):
        try:
            token = await machine_token(cfg.token, org_id, RESEARCH_TOKEN_SCOPE, send, resource=RESEARCH_AUDIENCE)
        except BusError as e:
            if "unreachable" in str(e):
                raise ResearchError(503, "token_unavailable", "Admetos is not answering. Try again shortly.") from e
            raise ResearchError(403, "not_installed",
                                "Marketer is not installed with research in this workspace's Admetos org.") from e
        kw: dict[str, Any] = {"headers": {"authorization": f"Bearer {token}", "accept": "application/json"}}
        if body is not None:
            kw["json"] = body
        try:
            res = await _admetos_call(send, method, f"{cfg.url}{path}", **kw)
        except httpx.HTTPError as e:
            raise ResearchError(503, "research_unreachable",
                                "Research did not answer in time. Nothing new was started; try again.") from e
        try:
            data = res.json()
        except ValueError:
            data = {}
        if 200 <= res.status_code < 300:
            return data
        if res.status_code == 401 and attempt == 0:
            _tokens.pop(token_key(cfg, org_id), None)
            continue
        raise _refusal(res.status_code, data if isinstance(data, dict) else {})
    raise ResearchError(401, "unauthorized", "Research refused Marketer's token.")


async def _send(method: str, url: str, **kw: Any) -> httpx.Response:
    if not url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise httpx.InvalidURL("research is reached over https only")
    async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
        return await client.request(method, url, **kw)


async def _for_user(user_id: str) -> tuple[ResearchConfig, str]:
    cfg = research_config()
    if cfg is None:
        raise ResearchError(501, "research_unconfigured", "Research isn't configured (RESEARCH_URL and the Admetos client).")
    org = await org_for_user(user_id)
    if not org:
        raise ResearchError(409, "no_org", "Research needs this account linked to an Admetos org. Sign in with Admetos to link it.")
    return cfg, org


# ------------------------------------------------------------ operations


async def search(user_id: str, objective: str, queries: list[str], *, mode: str = "advanced",
                 max_results: int = 10, send: Send | None = None) -> dict:
    cfg, org = await _for_user(user_id)
    return await call(cfg, org, "POST", "/v1/search",
                      {"objective": objective, "queries": queries, "mode": mode, "maxResults": max_results}, send)


async def catalog_search(user_id: str, query: str, limit: int = 10, send: Send | None = None) -> dict:
    cfg, org = await _for_user(user_id)
    return await call(cfg, org, "GET", f"/v1/catalog/search?{urlencode({'q': query, 'limit': limit})}", None, send)


async def catalog_describe(user_id: str, tool: str, send: Send | None = None) -> dict:
    if not TOOL_ID.match(tool):
        raise ResearchError(400, "invalid_request", "That is not a catalog tool id.")
    cfg, org = await _for_user(user_id)
    return await call(cfg, org, "GET", f"/v1/catalog/tools/{tool}", None, send)


async def catalog_call(user_id: str, tool: str, arguments: dict | None = None, *,
                       max_cost_micros: int | None = None, send: Send | None = None) -> dict:
    if not TOOL_ID.match(tool):
        raise ResearchError(400, "invalid_request", "That is not a catalog tool id.")
    body: dict[str, Any] = {"tool": tool, "arguments": arguments or {}}
    if max_cost_micros is not None:
        body["maxCostMicros"] = min(max(1, int(max_cost_micros)), CATALOG_CALL_CEILING_MICROS)
    cfg, org = await _for_user(user_id)
    return await call(cfg, org, "POST", "/v1/catalog/call", body, send)


def _domain(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


async def serp_pages(org_id: str, keyword: str, num_results: int = 8, send: Send | None = None) -> list[dict]:
    """Top pages for ``keyword`` in the shape ``articles.exa.serp_pages``
    returns, from research. Raises ``ResearchError``; the caller falls back."""
    cfg = research_config()
    if cfg is None:
        raise ResearchError(501, "research_unconfigured", "research is off")
    out = await call(cfg, org_id, "POST", "/v1/search", {
        "objective": f"Pages that rank for: {keyword}",
        "queries": [keyword[:200]],
        "mode": "fast",
        "maxResults": max(1, min(20, num_results)),
    }, send)
    hits = ((out or {}).get("result") or {}).get("results") or []
    pages: list[dict] = []
    for h in hits:
        if not isinstance(h, dict) or not isinstance(h.get("url"), str):
            continue
        excerpts = [e for e in (h.get("excerpts") or []) if isinstance(e, str)]
        text = "\n".join(excerpts)
        pages.append({
            "title": h.get("title") or "",
            "url": h["url"],
            "domain": _domain(h["url"]),
            "wordCountEstimate": None,
            "highlights": excerpts[:3],
            "excerpt": text[:2500],
        })
    return pages
