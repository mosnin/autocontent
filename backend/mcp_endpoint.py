"""The hosted MCP endpoint: Streamable HTTP at ``POST /api/mcp``.

The Admetos MCP gateway (ADR 0012) federates this endpoint under
``marketer_<tool>``, calling it with an Admetos access token for Marketer's
audience: a person's (their own account, in the org the token names) or an
agent's (the one account its org maps to). The account owner's personal
access token works here too, for any MCP client that speaks HTTP.

Nothing is reimplemented: the tools are the stdio server's registrations
(``marketer.mcp_server.build_server``), and each one calls the REST API
in-process with the caller's own bearer, so every rule the API enforces
(scopes per method, ownership, spend caps, a person for approvals) applies
again on every call. The tool's own scope is checked first
(``marketer.mcp_policy``).

Stateless JSON (no sessions, no server-initiated streams), as the gateway
expects. Rate limited per IP like every route, plus a bucket per verified
caller; auth failures share the API's brute-force bucket. The caller's
``traceparent`` is continued into the API calls each tool makes.
"""
from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass

import httpx
from fastapi import FastAPI, HTTPException
from limits import parse as parse_limit
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Message, Receive, Scope, Send

from marketer import admetos_bus, mcp_policy
from marketer.mcp_server import build_server
from marketer.sdk import MarketerClient

from .auth import McpCaller, resolve_mcp_caller
from .rate_limit import client_ip, limiter

log = logging.getLogger(__name__)

MCP_PATH = "/api/mcp"
# The base URL the tools' API client uses. Requests never leave the process
# (the transport is the app itself), so the host is only a label.
_INTERNAL_BASE = "http://marketer-api.internal"
CALLER_LIMIT = parse_limit("300/minute")
_CALLER_SCOPE = "mcp_caller"
TOOL_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class _Call:
    caller: McpCaller
    ip: str


_current: ContextVar[_Call | None] = ContextVar("marketer_mcp_call", default=None)


class HostedMCP:
    """ASGI endpoint: authenticate, rate limit, then hand to FastMCP."""

    # slowapi names a route by its endpoint's module and __name__.
    __name__ = "mcp_endpoint"

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self.server = build_server(
            client_factory=self._client,
            stateless_http=True,
            json_response=True,
            # Bearer auth, no cookies: DNS rebinding buys an attacker nothing,
            # and the public host is not localhost.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        self.server.streamable_http_app()  # creates the session manager

    @property
    def session_manager(self):
        return self.server.session_manager

    def _client(self) -> MarketerClient:
        call = _current.get()
        if call is None:  # a tool ran outside a request: refuse, never guess
            raise RuntimeError("no MCP caller in context")
        return MarketerClient(
            base_url=_INTERNAL_BASE,
            token=call.caller.token,
            timeout=TOOL_TIMEOUT_S,
            transport=httpx.ASGITransport(app=self._app, client=(call.ip, 0)),
            headers={"traceparent": admetos_bus.traceparent()},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        trace_id = admetos_bus.continue_trace(request.headers.get("traceparent"))
        ip = client_ip(request)
        try:
            caller = await resolve_mcp_caller(request)
        except HTTPException as e:
            headers = {"www-authenticate": 'Bearer error="invalid_token"'} if e.status_code == 401 else None
            await JSONResponse({"detail": e.detail}, e.status_code, headers=headers)(scope, receive, send)
            log.info("mcp: refused trace=%s -> %s", trace_id, e.status_code)
            return
        who = caller.ctx.agent_id or caller.ctx.user_id
        if not limiter.limiter.hit(CALLER_LIMIT, who, _CALLER_SCOPE):
            await JSONResponse({"detail": "rate limit exceeded"}, 429)(scope, receive, send)
            return

        status_code = 0

        async def send_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        call_token = _current.set(_Call(caller=caller, ip=ip))
        scope_token = mcp_policy.granted_scopes.set(caller.scopes)
        try:
            await self.session_manager.handle_request(scope, receive, send_status)
        except RuntimeError:
            # The session manager runs in the app's lifespan; without it there
            # is nothing to serve the request.
            log.exception("mcp: session manager not running trace=%s", trace_id)
            if not status_code:
                await JSONResponse({"detail": "mcp unavailable"}, 503)(scope, receive, send)
            return
        finally:
            mcp_policy.granted_scopes.reset(scope_token)
            _current.reset(call_token)
        log.info("mcp: %s %s trace=%s -> %s", caller.kind, who, trace_id, status_code)


def mount(app: FastAPI) -> HostedMCP:
    hosted = HostedMCP(app)
    app.add_route(MCP_PATH, hosted, methods=["POST"], include_in_schema=False)
    app.state.mcp = hosted
    return hosted
