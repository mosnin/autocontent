"""Run a campaign's audience against the Admetos Graph.

A campaign's audience is a Graph query stored as data
(``marketer.campaign_plan.AudienceQuery``). This module executes it, and
only this: ``GET /v1/graph/search`` or ``GET /v1/graph/neighbours`` on the
event bus (Admetos ADR 0067, scope ``events:read``), with a machine token for
the account's own org. Nothing is inferred from names and nothing is cached:
the Graph is the one read model of every record in the org, so the answer is
whatever it holds now.

When the bus is not configured, or the account is not linked to an Admetos
org, the answer is ``AudienceUnavailable``: the audience is not run and
nothing stands in for it.
"""
from __future__ import annotations

from typing import Any

import httpx

from . import admetos_bus, admetos_outbox
from .campaign_plan import AudienceQuery

READ_SCOPE = "events:read"


class AudienceUnavailable(Exception):
    """The Graph cannot be asked: not configured, or no org. Safe to show."""


class AudienceError(Exception):
    """The Graph was asked and did not answer. The reason names a status, never a body."""


def config() -> admetos_bus.BusConfig | None:
    """The same settings publishing needs (issuer, client, events URL)."""
    return admetos_outbox.publish_config()


async def org_for(user_id: str) -> str | None:
    """The Admetos org this account is linked to, if any."""
    from .db import get_pool  # noqa: PLC0415

    pool = await get_pool()
    return await pool.fetchval("select admetos_org_id from users where id = $1", user_id)


def _request(query: AudienceQuery) -> tuple[str, dict[str, str]]:
    stored = query.stored()
    if "search" in stored:
        return "/v1/graph/search", {k: str(v) for k, v in stored["search"].items()}
    return "/v1/graph/neighbours", {k: str(v) for k, v in stored["neighbours"].items()}


async def run(
    query: dict[str, Any] | AudienceQuery, *, org_id: str | None,
    cfg: admetos_bus.BusConfig | None = None, send: admetos_bus.Send | None = None,
) -> dict[str, Any]:
    """The Graph's answer to the audience, as the Graph gives it."""
    q = query if isinstance(query, AudienceQuery) else AudienceQuery.model_validate(query)
    cfg = cfg if cfg is not None else config()
    if cfg is None:
        raise AudienceUnavailable("the Admetos Graph is not configured")
    if not org_id:
        raise AudienceUnavailable("this account is not linked to an Admetos org")
    send = send or admetos_bus._default_send
    path, params = _request(q)
    try:
        token = await admetos_bus.machine_token(cfg, org_id, READ_SCOPE, send)
    except admetos_bus.BusError as e:
        raise AudienceError(str(e)) from None
    try:
        res = await admetos_bus._admetos_call(
            send, "GET", f"{cfg.events_url}{path}", params=params,
            headers={"authorization": f"Bearer {token}", "accept": "application/json"},
        )
    except httpx.HTTPError as e:
        raise AudienceError(f"graph unreachable: {type(e).__name__}") from None
    if res.status_code == 401:
        admetos_bus.evict_token(cfg, org_id, READ_SCOPE)
    if not (200 <= res.status_code < 300):
        raise AudienceError(f"graph HTTP {res.status_code}")
    try:
        body = res.json()
    except ValueError:
        raise AudienceError("graph answered with something that is not JSON") from None
    if not isinstance(body, dict):
        raise AudienceError("graph answered with something that is not an object")
    return body


__all__ = ["READ_SCOPE", "AudienceError", "AudienceUnavailable", "config", "org_for", "run"]
