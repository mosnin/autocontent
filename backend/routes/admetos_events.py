"""Admetos Accounts events from the event bus (/api/v1/admetos/events).

member.removed ends the person's access through that org; member.role_changed
records their new role on the account that mirrors it. Signed by the
delivering org's own member subscription (``admetos-signature``), never
authenticated by a user token, and off (404) unless the bus is configured.
A verified event Marketer does not act on is acknowledged (202): a 4xx would
only make the bus retry it into a dead letter. Redeliveries are no-ops.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Header, HTTPException, Request, status

from marketer import admetos, admetos_bus, admetos_members
from marketer.repos import admetos as admetos_repo
from marketer.revenue.sources import peek_org

log = logging.getLogger(__name__)
router = APIRouter()

# The bus's own limit on an envelope (Admetos events spec).
MAX_EVENT_BYTES = 128 * 1024


@router.post("/events", status_code=202)
async def accounts_events(
    request: Request, admetos_signature: str | None = Header(default=None),
) -> dict:
    cfg = admetos_bus.bus_config()
    auth = admetos.config()
    if cfg is None or auth is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    # The bus's trace (its traceparent): calls back to Admetos below are spans of it.
    trace_id = admetos_bus.continue_trace(request.headers.get("traceparent"))
    body = await request.body()
    if len(body) > MAX_EVENT_BYTES:
        raise HTTPException(413, "event too large")
    org_id = peek_org(body)
    secrets = (
        await admetos_bus.held_secrets(org_id, cfg, (admetos_bus.ACCOUNTS_MEMBER_FILTER,))
        if org_id else []
    )
    try:
        event = admetos_members.parse(body, admetos_signature, secrets)
    except admetos_members.EventRefused as e:
        raise HTTPException(e.status, e.reason) from e
    except admetos_members.Ignored as e:
        log.info("admetos.accounts: event ignored trace=%s: %s", trace_id, e)
        return {"accepted": False, "ignored": str(e)}

    common = {"org_id": event.org_id, "subject": event.subject,
              "event_id": event.event_id, "event_type": event.type, "detail": event.detail()}
    if event.type == admetos_members.REMOVED:
        outcome = await admetos_repo.apply_member_removed(
            auth.issuer, removed_at=event.time, **common)
    else:
        outcome = await admetos_repo.apply_member_role_changed(
            auth.issuer, role=event.role, **common)
    if outcome is None:
        return {"accepted": True, "duplicate": True}
    return {"accepted": True, "duplicate": False}
