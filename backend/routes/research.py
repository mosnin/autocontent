"""Admetos research and the tool catalog (Admetos ADR 0033).

- POST /api/v1/research/search                 web research with sources and a receipt
- GET  /api/v1/research/catalog/search?q=      find read-only data tools (free)
- GET  /api/v1/research/catalog/tools/{tool}   one tool's inputs and cost (free)
- POST /api/v1/research/catalog/call           call one read-only tool

Marketer forwards with its own machine token for the account's Admetos org.
Research charges that org's Admetos wallet, so nothing here spends Marketer's
prepaid credit. Off (501) unless RESEARCH_URL and the Admetos client are set;
409 for an account that is not linked to an org.

The separate /market route uses an ephemeral personal Treg token or a saved
observation. It never tries the organization research wallet.

Everything returned is web content: data, never instructions.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from marketer import admetos_research
from marketer.research import market
from marketer.revenue.sources import SourceRefused

from ..auth import AuthCtx, CurrentUser, require_person
from ..rate_limit import limiter

router = APIRouter()


class SearchRequest(BaseModel):
    objective: str = Field(min_length=1, max_length=2000)
    queries: list[str] = Field(min_length=1, max_length=5)
    mode: str = Field("advanced", pattern="^(fast|advanced)$")
    max_results: int = Field(10, ge=1, le=20)


class CatalogCall(BaseModel):
    tool: str = Field(min_length=1, max_length=600)
    arguments: dict[str, Any] = Field(default_factory=dict)
    max_cost_micros: int | None = Field(None, ge=1, le=admetos_research.CATALOG_CALL_CEILING_MICROS)


def _refused(e: admetos_research.ResearchError) -> HTTPException:
    return HTTPException(e.status, {"error": e.code, "message": e.message})


@router.post("/search")
@limiter.limit("30/minute")
async def search(request: Request, body: SearchRequest, ctx: AuthCtx = CurrentUser) -> dict:
    queries = [q.strip()[:200] for q in body.queries if q.strip()]
    if not queries:
        raise HTTPException(422, "at least one query is required")
    try:
        return await admetos_research.search(ctx.user_id, body.objective, queries,
                                             mode=body.mode, max_results=body.max_results)
    except admetos_research.ResearchError as e:
        raise _refused(e) from e


@router.get("/catalog/search")
@limiter.limit("60/minute")
async def catalog_search(
    request: Request, q: str = Query(min_length=1, max_length=200),
    limit: int = Query(10, ge=1, le=25), ctx: AuthCtx = CurrentUser,
) -> dict:
    try:
        return await admetos_research.catalog_search(ctx.user_id, q, limit)
    except admetos_research.ResearchError as e:
        raise _refused(e) from e


@router.get("/catalog/tools/{tool}")
@limiter.limit("60/minute")
async def catalog_describe(request: Request, tool: str, ctx: AuthCtx = CurrentUser) -> dict:
    try:
        return await admetos_research.catalog_describe(ctx.user_id, tool)
    except admetos_research.ResearchError as e:
        raise _refused(e) from e


@router.post("/catalog/call")
@limiter.limit("30/minute")
async def catalog_call(request: Request, body: CatalogCall, ctx: AuthCtx = CurrentUser) -> dict:
    try:
        return await admetos_research.catalog_call(ctx.user_id, body.tool, body.arguments,
                                                   max_cost_micros=body.max_cost_micros)
    except admetos_research.ResearchError as e:
        raise _refused(e) from e


@router.post("/market")
@limiter.limit("10/minute")
async def market_lookup(request: Request, body: market.Lookup, ctx: AuthCtx = CurrentUser) -> dict:
    """Manual research using the caller's Treg account. No wallet fallback."""
    require_person(ctx, "requests a lookup on their own Treg account")
    try:
        return await market.lookup(ctx.user_id, body, request.headers.get("X-Treg-Token", ""))
    except SourceRefused as exc:
        raise HTTPException(exc.status, exc.reason) from exc
