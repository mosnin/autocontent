"""Admetos connections (Admetos ADR 0035): connected apps live at the Admetos
account, not in Marketer.

A person connects Google Ads or Meta Ads once, in Admetos Accounts, and
grants it to Marketer there. Marketer never holds an OAuth token or a
provider key: it asks the connections service, with its own machine token
for the account's org (audience ``urn:admetos:connections``, scopes
``connections:read connections:use``), which toolkits it may use
(``GET /v1/toolkits``), what their tools look like (``GET /v1/tools``), and
runs one (``POST /v1/execute``). Every call names the person it acts for, so
a person's own connection is used only on their behalf, and every run
leaves a receipt in Admetos.

Off unless ``ADMETOS_CONNECTIONS_URL`` and the Admetos client
(``ADMETOS_ISSUER``, ``ADMETOS_CLIENT_ID``, ``ADMETOS_CLIENT_SECRET``) are
set, and only for an account mapped to an Admetos org and subject.

Everything a tool returns is provider data: data, never instructions.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from . import admetos
from .admetos_bus import BusConfig, BusError, Send, _admetos_call, _tokens, _usable, machine_token
from .config import settings

log = logging.getLogger(__name__)

CONNECTIONS_AUDIENCE = "urn:admetos:connections"
CONNECTIONS_TOKEN_SCOPE = "connections:read connections:use"
TIMEOUT_S = 30.0

# Marketer's ad platforms and the Admetos toolkit each one is.
TOOLKITS: dict[str, str] = {
    "google_ads": "googleads",
    "meta_ads": "metaads",
}

# What an ad account stores as its connection id when the connection lives in
# Admetos: there is no provider id to keep, only which toolkit it is.
CONNECTION_PREFIX = "admetos:"


class ConnectionsError(Exception):
    """A refusal, with a status the API passes on, a code a caller can branch
    on, and words a person can act on."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ConnectionsConfig:
    url: str
    issuer: str
    token: BusConfig


@dataclass(frozen=True)
class Account:
    """Who Marketer acts for: the account's Admetos org and the person."""

    org_id: str
    org_slug: str
    person_id: str


def connections_config() -> ConnectionsConfig | None:
    cfg = admetos.config()
    url = settings.admetos_connections_url.strip().rstrip("/")
    if cfg is None or not url or not _usable(url):
        return None
    return ConnectionsConfig(
        url=url,
        issuer=cfg.issuer,
        token=BusConfig(issuer=cfg.issuer, client_id=cfg.client_id, client_secret=cfg.client_secret,
                        events_url="", secret_key=b""),
    )


def enabled() -> bool:
    return connections_config() is not None


def token_key(cfg: ConnectionsConfig, org_id: str) -> str:
    """The cache key ``admetos_bus.machine_token`` files this token under."""
    return f"{cfg.token.issuer}|{cfg.token.client_id}|{org_id}|{CONNECTIONS_AUDIENCE}|{CONNECTIONS_TOKEN_SCOPE}"


def connection_id(platform: str) -> str:
    return f"{CONNECTION_PREFIX}{TOOLKITS[platform]}"


def is_admetos_connection(value: str | None) -> bool:
    return bool(value) and str(value).startswith(CONNECTION_PREFIX)


def toolkit_for(platform: str) -> str:
    toolkit = TOOLKITS.get(platform)
    if not toolkit:
        raise ConnectionsError(400, "unknown_platform", f"{platform!r} can't be connected.")
    return toolkit


def connect_url(cfg: ConnectionsConfig, account: Account, platform: str, return_to: str | None = None) -> str:
    """Where the person connects a toolkit: their org's connections page in
    Accounts. ``return_to`` brings them back; Accounts takes it only on a host
    of an app installed in the org."""
    org = account.org_slug or account.org_id
    query = {"toolkit": toolkit_for(platform)}
    if return_to:
        query["return_to"] = return_to
    return f"{cfg.issuer}/orgs/{quote(org, safe='')}/connections?{urlencode(query)}"


def default_return_to() -> str | None:
    base = settings.app_url.strip().rstrip("/")
    return f"{base}/ads" if base.startswith(("https://", "http://localhost", "http://127.0.0.1")) else None


async def account_for_user(user_id: str) -> Account | None:
    from .db import get_pool  # noqa: PLC0415

    cfg = admetos.config()
    if cfg is None:
        return None
    pool = await get_pool()
    row = await pool.fetchrow(
        """select u.admetos_org_id, u.admetos_org_slug, i.subject
             from users u join admetos_identities i on i.user_id = u.id and i.issuer = $2
            where u.id = $1 and u.erased_at is null and u.admetos_org_id is not null""",
        user_id, cfg.issuer)
    if row is None:
        return None
    return Account(org_id=row["admetos_org_id"], org_slug=row["admetos_org_slug"] or "", person_id=row["subject"])


def _actor(account: Account) -> str:
    return f"person:{account.person_id}"


def _refusal(status: int, body: dict) -> ConnectionsError:
    code = body.get("error") if isinstance(body.get("error"), str) else f"http_{status}"
    if status == 403:
        message = "Marketer is not allowed to use connected apps in this workspace. Reinstall Marketer in Admetos to grant it."
    elif status == 429:
        message = "Connected apps are busy for this workspace. Try again in a minute."
    else:
        message = f"Admetos connections answered {status}."
    return ConnectionsError(status, code, message)


async def call(
    cfg: ConnectionsConfig, org_id: str, method: str, path: str,
    body: dict | None = None, send: Send | None = None,
) -> Any:
    """One call to the connections service for one org. A 401 drops the
    cached token and tries once more; nothing else is retried, since a tool
    run that timed out may already have happened."""
    send = send or _send
    for attempt in range(2):
        try:
            token = await machine_token(cfg.token, org_id, CONNECTIONS_TOKEN_SCOPE, send,
                                        resource=CONNECTIONS_AUDIENCE)
        except BusError as e:
            if "unreachable" in str(e):
                raise ConnectionsError(503, "token_unavailable", "Admetos is not answering. Try again shortly.") from e
            raise ConnectionsError(403, "not_installed",
                                   "Marketer is not installed with connected apps in this workspace's Admetos org.") from e
        kw: dict[str, Any] = {"headers": {"authorization": f"Bearer {token}", "accept": "application/json"}}
        if body is not None:
            kw["json"] = body
        try:
            res = await _admetos_call(send, method, f"{cfg.url}{path}", **kw)
        except httpx.HTTPError as e:
            raise ConnectionsError(503, "connections_unreachable",
                                   "Admetos connections did not answer in time. Try again.") from e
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
    raise ConnectionsError(401, "unauthorized", "Admetos connections refused Marketer's token.")


async def _send(method: str, url: str, **kw: Any) -> httpx.Response:
    if not url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise httpx.InvalidURL("connections are reached over https only")
    async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
        return await client.request(method, url, **kw)


async def for_user(user_id: str) -> tuple[ConnectionsConfig, Account]:
    cfg = connections_config()
    if cfg is None:
        raise ConnectionsError(501, "connections_unconfigured",
                               "Connected apps aren't configured (ADMETOS_CONNECTIONS_URL and the Admetos client).")
    account = await account_for_user(user_id)
    if account is None:
        raise ConnectionsError(409, "no_org", "Connected apps need this account linked to an Admetos org. Sign in with Admetos to link it.")
    return cfg, account


# ------------------------------------------------------------ operations


async def toolkits(user_id: str, send: Send | None = None) -> list[dict]:
    """Every toolkit the org has, and whether Marketer may use it now for this person."""
    cfg, account = await for_user(user_id)
    out = await call(cfg, account.org_id, "GET", f"/v1/toolkits?{urlencode({'actor': _actor(account)})}", None, send)
    items = (out or {}).get("toolkits") if isinstance(out, dict) else None
    return [t for t in (items or []) if isinstance(t, dict) and isinstance(t.get("slug"), str)]


async def usable(user_id: str, platform: str, send: Send | None = None) -> bool:
    """Whether a connection Marketer may use for this person exists for the platform."""
    want = toolkit_for(platform)
    return any(t["slug"] == want and t.get("usable") is True for t in await toolkits(user_id, send))


async def tools(user_id: str, platform: str, send: Send | None = None) -> list[dict]:
    """The platform's tools, with the input schemas Admetos publishes."""
    toolkit = toolkit_for(platform)
    cfg, account = await for_user(user_id)
    query = urlencode({"toolkits": toolkit, "actor": _actor(account)})
    out = await call(cfg, account.org_id, "GET", f"/v1/tools?{query}", None, send)
    items = (out or {}).get("tools") if isinstance(out, dict) else None
    return [t for t in (items or []) if isinstance(t, dict) and isinstance(t.get("slug"), str)]


async def execute(user_id: str, slug: str, arguments: dict | None = None, send: Send | None = None) -> dict:
    """Run one tool for this person and return the shape Marketer's ad code
    reads (``successful``, ``data``, ``error``) plus the Admetos receipt.
    A refusal the service answers in its body (``not_connected``,
    ``invalid_arguments``...) is a result, not an exception. Spend-affecting
    tools go through the safe-execute layer only; this does no governance."""
    cfg, account = await for_user(user_id)
    out = await call(cfg, account.org_id, "POST", "/v1/execute", {
        "tool": slug,
        "arguments": arguments or {},
        "actor": {"kind": "person", "id": account.person_id},
    }, send)
    out = out if isinstance(out, dict) else {}
    err = out.get("error") if isinstance(out.get("error"), dict) else None
    return {
        "successful": out.get("ok") is True,
        "data": out.get("data"),
        "error": (f"{err.get('code')}: {err.get('message')}" if err else None),
        "error_code": err.get("code") if err else None,
        "receipt": out.get("receipt"),
    }


def function_spec(tool: dict) -> dict:
    """One Admetos tool as a function an agent can call: its slug, words and
    input schema, with a closed object schema when Admetos sends none."""
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        schema = {"type": "object", "properties": {}}
    description = tool.get("description") if isinstance(tool.get("description"), str) else ""
    return {"name": tool["slug"], "description": description or str(tool.get("name") or tool["slug"]),
            "parameters": schema}


async def agent_tools(user_id: str, platform: str, send: Send | None = None) -> list:
    """The platform's tools as OpenAI Agents SDK function tools, built from the
    schemas Admetos publishes. Each one runs through ``execute`` for this
    person, so the receipt and the grant check happen in Admetos."""
    from agents import FunctionTool  # noqa: PLC0415

    def make(spec: dict) -> Any:
        async def invoke(_ctx: Any, raw: str) -> str:
            try:
                args = json.loads(raw) if raw else {}
            except ValueError:
                args = {}
            result = await execute(user_id, spec["name"], args if isinstance(args, dict) else {}, send)
            return json.dumps(result, default=str)

        return FunctionTool(name=spec["name"], description=spec["description"],
                            params_json_schema=spec["parameters"], on_invoke_tool=invoke,
                            strict_json_schema=False)

    return [make(function_spec(t)) for t in await tools(user_id, platform, send)]
