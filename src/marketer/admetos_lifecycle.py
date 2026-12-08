"""Admetos org and agent lifecycle events, the consuming side.

Besides membership (``admetos_members``), Marketer consumes:

- ``com.admetos.accounts.installation.removed`` (``data.appId`` must be
  ``marketer``): the org uninstalled Marketer. Its Admetos sessions end and
  its tokens are refused until a sign-in through the org shows it is back.
- ``com.admetos.accounts.organization.deleted``: the same, for good, and no
  account stays mapped to the org.
- ``com.admetos.accounts.agent.revoked`` (``data.agentId``): Accounts'
  operator kill switch (ADR 0011). The agent's tokens are refused for good.
- ``com.admetos.govern.agent.deleted``: the same, from Govern.
- ``com.admetos.govern.agent.status_changed`` (``data.status``): any status
  but ``active`` refuses the agent's tokens; ``active`` lifts only a block a
  Govern status set, and only when it is newer (``repos.admetos``).

Accounts events must come from ``adm://accounts`` and name the envelope's
org in ``data.org``; Govern's must come from ``adm://govern`` or one of its
instances (``adm://govern/<instance>``). A verified event that fails those
checks is acknowledged and changes nothing.

Admetos's events spec says the two org events cannot reach the app being
removed or the apps of a deleted workspace (the grant is gone when the event
fans out). Marketer handles them anyway, so the effect is right if one is
ever delivered.

``parse`` verifies the signature against the delivering org's subscription
for that event type and trusts nothing before it matches. Applying the event
is ``repos.admetos``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from .admetos_bus import LIFECYCLE_TYPES, check_signature
from .admetos_members import EventRefused, Ignored, _id, _time

ACCOUNTS_SOURCE = "adm://accounts"
GOVERN_SOURCE = "adm://govern"
APP_ID = "marketer"

INSTALLATION_REMOVED = "com.admetos.accounts.installation.removed"
ORGANIZATION_DELETED = "com.admetos.accounts.organization.deleted"
AGENT_REVOKED = "com.admetos.accounts.agent.revoked"
GOVERN_AGENT_STATUS_CHANGED = "com.admetos.govern.agent.status_changed"
GOVERN_AGENT_DELETED = "com.admetos.govern.agent.deleted"

AGENT_ID = re.compile(r"^agt_[A-Za-z0-9_]{8,64}$")

# Why an agent's tokens are refused. Revoked and deleted are for good; a
# Govern status lasts until Govern says active.
PERMANENT_BLOCKS = ("revoked", "govern_deleted")


@dataclass(frozen=True)
class LifecycleEvent:
    type: str
    event_id: str
    org_id: str
    # "org_ended", "agent_stopped" or "agent_active"
    kind: str
    time: datetime
    # org_ended: "installation_removed" or "organization_deleted"
    end_reason: str | None = None
    agent_id: str | None = None
    # agent_stopped: "revoked", "govern_deleted" or "govern_status"
    block: str | None = None
    status: str | None = None

    def detail(self) -> dict:
        """What the audit row keeps: ids, the reason and the status, nothing else."""
        out: dict = {"org": self.org_id}
        for key in ("end_reason", "agent_id", "block", "status"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out


def parse(
    body: bytes, signature: str | None, secrets: list[str], *, now: float | None = None
) -> LifecycleEvent:
    """Verify and validate one delivery. A bad signature is 401, a malformed
    envelope 422. A verified event Marketer does not act on raises Ignored."""
    result = check_signature([s for s in secrets if s], body, signature, now=now)
    if result != "ok":
        raise EventRefused(401, {
            "missing": "missing admetos-signature",
            "malformed": "malformed admetos-signature",
            "stale": "admetos-signature is too old",
        }.get(result, "admetos-signature does not match"))
    try:
        env = json.loads(body)
    except ValueError as e:
        raise EventRefused(422, "body is not JSON") from e
    if not isinstance(env, dict) or env.get("specversion") != "1.0":
        raise EventRefused(422, "body is not a CloudEvents 1.0 envelope")
    etype = env.get("type")
    if etype not in LIFECYCLE_TYPES:
        raise Ignored(f"unsupported event type {etype!r}")
    event_id, org_id = _id(env.get("id")), _id(env.get("orgid"))
    if event_id is None:
        raise EventRefused(422, "event id missing")
    if org_id is None:
        raise EventRefused(422, "orgid missing")
    data = env.get("data")
    if not isinstance(data, dict):
        raise EventRefused(422, "data missing")
    at = _time(env.get("time"))
    source = env.get("source")

    if etype in (GOVERN_AGENT_STATUS_CHANGED, GOVERN_AGENT_DELETED):
        if not isinstance(source, str) or not (
                source == GOVERN_SOURCE or source.startswith(f"{GOVERN_SOURCE}/")):
            raise Ignored("a Govern event not from Govern")
        agent_id = data.get("agentId") if isinstance(data.get("agentId"), str) else env.get("subject")
        if not isinstance(agent_id, str) or not AGENT_ID.match(agent_id):
            raise Ignored("no agt_ agent id")
        if etype == GOVERN_AGENT_DELETED:
            return LifecycleEvent(type=etype, event_id=event_id, org_id=org_id, kind="agent_stopped",
                                  time=at, agent_id=agent_id, block="govern_deleted")
        status = data.get("status")
        if not isinstance(status, str) or not status or len(status) > 64:
            raise EventRefused(422, "data.status missing")
        if status == "active":
            return LifecycleEvent(type=etype, event_id=event_id, org_id=org_id, kind="agent_active",
                                  time=at, agent_id=agent_id, status=status)
        return LifecycleEvent(type=etype, event_id=event_id, org_id=org_id, kind="agent_stopped",
                              time=at, agent_id=agent_id, block="govern_status", status=status)

    if source != ACCOUNTS_SOURCE:
        raise Ignored("an Accounts event not from Accounts")
    # A payload that disagrees with its own envelope names no org reliably.
    if _id(data.get("org")) != org_id:
        raise Ignored("data disagrees with the envelope")
    if etype == ORGANIZATION_DELETED:
        return LifecycleEvent(type=etype, event_id=event_id, org_id=org_id, kind="org_ended",
                              time=at, end_reason="organization_deleted")
    if etype == INSTALLATION_REMOVED:
        if data.get("appId") != APP_ID:
            raise Ignored("another app was uninstalled")
        return LifecycleEvent(type=etype, event_id=event_id, org_id=org_id, kind="org_ended",
                              time=at, end_reason="installation_removed")
    agent_id = data.get("agentId")
    if not isinstance(agent_id, str) or not AGENT_ID.match(agent_id):
        raise Ignored("no agt_ agent id")
    return LifecycleEvent(type=etype, event_id=event_id, org_id=org_id, kind="agent_stopped",
                          time=at, agent_id=agent_id, block="revoked")
