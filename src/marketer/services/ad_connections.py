"""Connect ad platforms to a user, persisting the result in ad_accounts.

Two providers, one choice per account. When Admetos connections are
configured and the account is linked to an Admetos org, the platform is
connected in Admetos Accounts (``admetos_connections``): Marketer stores no
provider id, only which toolkit it is, and asks Admetos whether it may use
it. Otherwise it is the Composio OAuth flow (``composio_client``). Every call
can raise AdsDisabled or ConnectionsError, which callers surface as a clean
4xx."""
from __future__ import annotations

from uuid import UUID

from ..config import settings
from ..repos import ads as ads_repo
from ..repos.ads import AdAccount
from .. import admetos_connections
from . import composio_client

# Composio connection statuses → our ad_account.status vocabulary.
_ACTIVE = {"ACTIVE"}
_FAILED = {"FAILED", "EXPIRED", "DELETED", "INACTIVE"}


def _map_status(composio_status: str) -> str:
    s = composio_status.upper()
    if s in _ACTIVE:
        return "active"
    if s in _FAILED:
        return "error"
    return "pending"


async def start_connection(*, user_id: str, platform: str) -> dict:
    """Begin an OAuth connection. Creates/updates a pending ad_account holding
    the Composio connection id and returns the redirect URL the user opens to
    authorize. Raises AdsDisabled if the feature/platform isn't configured."""
    if settings.ads_enabled and admetos_connections.enabled():
        account = await admetos_connections.account_for_user(user_id)
        if account is not None:
            return await _start_in_admetos(user_id=user_id, platform=platform, account=account)
    init = composio_client.initiate_connection(user_id=user_id, platform=platform)
    account = await ads_repo.create_account(
        user_id=user_id,
        platform=platform,
        composio_connection_id=init.connection_id,
        status="pending",
    )
    return {
        "account_id": str(account.id),
        "redirect_url": init.redirect_url,
        "platform": platform,
    }


async def _start_in_admetos(*, user_id: str, platform: str, account) -> dict:
    """The connection is made in Accounts; the ad account records which toolkit
    it is and stays pending until Admetos says Marketer may use it."""
    cfg = admetos_connections.connections_config()
    if platform not in admetos_connections.TOOLKITS or cfg is None:
        raise composio_client.AdsDisabled(f"platform {platform!r} is not connectable")
    url = admetos_connections.connect_url(cfg, account, platform, admetos_connections.default_return_to())
    row = await ads_repo.create_account(
        user_id=user_id,
        platform=platform,
        composio_connection_id=admetos_connections.connection_id(platform),
        status="pending",
    )
    return {"account_id": str(row.id), "redirect_url": url, "platform": platform, "provider": "admetos"}


async def _admetos_status(user_id: str, account: AdAccount) -> str | None:
    """active when Admetos says Marketer may use the platform for this person;
    pending while it never was; error once a usable connection went away
    (disconnected or expired in Accounts). None when Admetos can't say."""
    try:
        ok = await admetos_connections.usable(user_id, account.platform)
    except admetos_connections.ConnectionsError:
        return None
    if ok:
        return "active"
    return "error" if account.status == "active" else "pending"


async def refresh_status(*, user_id: str, account_id: UUID) -> AdAccount | None:
    """Poll Composio for the connection's live status and mirror it onto the
    ad_account. No-op (returns the account unchanged) if it has no connection
    id yet."""
    account = await ads_repo.get_account(account_id, user_id=user_id)
    if account is None:
        return None
    if not account.composio_connection_id:
        return account
    if admetos_connections.is_admetos_connection(account.composio_connection_id):
        mapped_admetos = await _admetos_status(user_id, account)
        if mapped_admetos is None or mapped_admetos == account.status:
            return account
        return await ads_repo.set_account_status(account_id, user_id=user_id, status=mapped_admetos)
    try:
        raw = composio_client.connection_status(
            connection_id=account.composio_connection_id
        )
    except composio_client.AdsDisabled:
        # Feature turned off mid-flight; leave the stored status alone.
        return account
    mapped = _map_status(raw)
    if mapped == account.status:
        return account
    return await ads_repo.set_account_status(
        account_id, user_id=user_id, status=mapped
    )


async def disconnect(*, user_id: str, account_id: UUID) -> AdAccount | None:
    """Revoke the Composio connection and mark the account disconnected. Best-
    effort on the Composio side; the local status flip always happens. A
    connection that lives in Admetos is the person's to remove in Accounts
    (other products may use it): Marketer only stops using it here."""
    account = await ads_repo.get_account(account_id, user_id=user_id)
    if account is None:
        return None
    if account.composio_connection_id and not admetos_connections.is_admetos_connection(
        account.composio_connection_id
    ):
        try:
            composio_client.disconnect(
                connection_id=account.composio_connection_id
            )
        except composio_client.AdsDisabled:
            pass
    return await ads_repo.set_account_status(
        account_id, user_id=user_id, status="disconnected"
    )


async def agent_tools(*, user_id: str, account_id: UUID) -> list:
    """The account's platform tools for an agent: built from the schemas
    Admetos publishes when the connection lives there, else Composio's."""
    account = await ads_repo.get_account(account_id, user_id=user_id)
    if account is None or account.status != "active":
        return []
    if admetos_connections.is_admetos_connection(account.composio_connection_id):
        return await admetos_connections.agent_tools(user_id, account.platform)
    return composio_client.get_agent_tools(user_id=user_id, platform=account.platform)


async def execute_tool(*, user_id: str, account_id: UUID, slug: str, arguments: dict) -> dict:
    """Run one platform tool for the account's owner, through Admetos when the
    connection lives there. Spend-affecting slugs go through the safe-execute
    layer only; this does no governance."""
    account = await ads_repo.get_account(account_id, user_id=user_id)
    if account is None:
        raise composio_client.AdsDisabled("no such ad account")
    if admetos_connections.is_admetos_connection(account.composio_connection_id):
        return await admetos_connections.execute(user_id, slug, arguments)
    return composio_client.execute_tool(user_id=user_id, slug=slug, arguments=arguments)
