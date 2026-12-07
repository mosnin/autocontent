"""Sign in with Admetos: the backend half of the relying party.

The web app runs the browser flow and calls these server-to-server:

  POST /session             verified tokens in, an opaque Marketer session out
                            (client-authenticated: HTTP Basic, the web
                            client's id and secret)
  POST /session/end         sign-out; the bearer is the session itself
  POST /backchannel-logout  a logout token forwarded by the web app's public
                            back-channel endpoint (client-authenticated)

Every route answers 404 while Admetos is not configured, so turning it off
leaves no surface behind.
"""
from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from marketer import admetos, admetos_bus
from marketer.repos import admetos as admetos_repo

from ..auth import _consume_failure_token

logger = logging.getLogger(__name__)

# Codes the web app may show differently; everything else is a generic failure.
_USER_FACING = {"account_linked_elsewhere", "account_suspended"}


def _config_or_404() -> admetos.AdmetosConfig:
    cfg = admetos.config()
    if cfg is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return cfg


# Router-level so the 404 wins over body validation: while off, the routes
# look exactly like routes that do not exist.
router = APIRouter(dependencies=[Depends(_config_or_404)])


def _require_client(request: Request, cfg: admetos.AdmetosConfig) -> None:
    if not admetos.client_authenticated(request.headers.get("authorization"), cfg):
        _consume_failure_token(request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "client authentication failed")


class SessionStart(BaseModel):
    id_token: str = Field(min_length=1, max_length=16_384)
    access_token: str = Field(min_length=1, max_length=16_384)
    nonce: str = Field(min_length=16, max_length=256)


class SessionStarted(BaseModel):
    session_token: str
    expires_at: datetime
    linked: bool


async def _subscribe_org(org_id: str) -> None:
    """Make sure the bus delivers this org's Scalar deals. Background work:
    a sign-in never waits on the bus or fails because of it."""
    if admetos_bus.bus_config() is None:
        return
    result = await admetos_bus.ensure_subscriptions(org_id)
    if not result.ok:
        logger.info("admetos.subscriptions_not_ensured", extra={"reason": result.reason})


@router.post("/session", response_model=SessionStarted)
async def start_session(
    request: Request, body: SessionStart, background: BackgroundTasks
) -> SessionStarted:
    cfg = _config_or_404()
    trace_id = admetos_bus.continue_trace(request.headers.get("traceparent"))
    _require_client(request, cfg)
    try:
        ident = await admetos.verify_sign_in(
            body.id_token, body.access_token, nonce=body.nonce, cfg=cfg
        )
        outcome = await admetos_repo.sign_in(cfg.issuer, ident)
    except admetos.AdmetosError as e:
        # Reason codes only; never token contents.
        logger.info("admetos.sign_in_refused", extra={"reason": e.reason, "trace_id": trace_id})
        detail = e.reason if e.reason in _USER_FACING else "sign_in_refused"
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail) from e
    if outcome.linked:
        logger.info("admetos.account_linked", extra={"user_id": outcome.user_id})
    background.add_task(_subscribe_org, ident.org.id)
    return SessionStarted(
        session_token=outcome.session_token,
        expires_at=outcome.expires_at,
        linked=outcome.linked,
    )


@router.post("/session/end", status_code=status.HTTP_204_NO_CONTENT)
async def end_session(request: Request) -> None:
    _config_or_404()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        await admetos_repo.end_session(auth.split(" ", 1)[1])


class BackchannelLogout(BaseModel):
    logout_token: str = Field(min_length=1, max_length=16_384)


@router.post("/backchannel-logout")
async def backchannel_logout(request: Request, body: BackchannelLogout) -> dict[str, int]:
    cfg = _config_or_404()
    trace_id = admetos_bus.continue_trace(request.headers.get("traceparent"))
    _require_client(request, cfg)
    try:
        target = await admetos.verify_logout_token(body.logout_token, cfg=cfg)
    except admetos.AdmetosError as e:
        logger.info("admetos.logout_refused", extra={"reason": e.reason, "trace_id": trace_id})
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_request") from e
    if not await admetos_repo.consume_logout_jti(cfg.issuer, target.jti, target.acceptable_until):
        logger.info("admetos.logout_refused", extra={"reason": "replay", "trace_id": trace_id})
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_request")
    revoked = await admetos_repo.revoke(cfg.issuer, sid=target.sid, sub=target.sub)
    return {"revoked": revoked}
