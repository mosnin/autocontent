"""Admetos Accounts membership and person events, the consuming side.

Accounts publishes ``com.admetos.accounts.member.removed``,
``com.admetos.accounts.member.role_changed`` and
``com.admetos.accounts.person.erased`` (Admetos contracts
``ACCOUNTS_EVENT_TYPES`` / ``ACCOUNTS_EVENT_DATA``; erasure is ADR 0020):
source ``adm://accounts``, subject ``urn:admetos:accounts:person:<userId>``,
ids only in ``data``. Marketer subscribes per org with the wildcards
``com.admetos.accounts.member.*`` and ``com.admetos.accounts.person.*``
(``admetos_bus.SUBSCRIPTIONS``) and the bus delivers them signed, like
Scalar's deals.

``parse`` verifies the signature against the delivering org's Accounts
subscription secrets and validates the envelope; it trusts nothing before
the signature matches. Applying the event is ``repos.admetos``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from .admetos_bus import ACCOUNTS_MEMBER_TYPES, ACCOUNTS_PERSON_TYPES, check_signature

SOURCE = "adm://accounts"
REMOVED = "com.admetos.accounts.member.removed"
ROLE_CHANGED = "com.admetos.accounts.member.role_changed"
ERASED = "com.admetos.accounts.person.erased"
# What an erased person's name becomes wherever Marketer kept a copy of it.
FORMER_MEMBER = "Former member"
ROLES = ("owner", "admin", "member")
REASONS = ("removed", "left")
PERSON_URN = re.compile(r"^urn:admetos:accounts:person:(.+)$")


# A sign-in whose token predates the newest membership change applied.
MEMBERSHIP_STALE = "membership_stale"


def read_membership_version(value: object) -> int | None:
    """``membershipVersion`` as the contracts define it: an integer of at
    least 1 that is safe in JavaScript. Anything else reads as absent."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 2**53 - 1 else None


def membership_change_applies(mark: int | None, version: int | None) -> bool:
    """Membership changes apply newest first, whatever order they arrive in.
    Marketer keeps the newest version it admitted per (org, person) as a mark
    that outlives the membership; a change, a sign-in or a person token
    applies only when its version is not older than the mark. Once a stamped
    change applied, an unstamped one is older."""
    if version is None:
        return mark is None
    return mark is None or version >= mark


class EventRefused(Exception):
    """A delivery that must not be applied. ``status`` is the HTTP answer."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class MemberEvent:
    type: str
    event_id: str
    org_id: str
    subject: str  # the Admetos person id, which is the OIDC subject
    member_id: str | None  # None for person.erased, which names no membership
    role: str | None
    previous_role: str | None
    reason: str | None
    by: str
    time: datetime
    # Orders this change against others for the same person (membership_change_applies).
    membership_version: int | None = None

    def detail(self) -> dict:
        """What the audit row keeps: ids, roles and the version, nothing else."""
        out: dict = {"org": self.org_id, "by": self.by}
        if self.membership_version is not None:
            out["membership_version"] = self.membership_version
        if self.member_id is not None:
            out["member_id"] = self.member_id
        if self.role is not None:
            out["role"] = self.role
        if self.previous_role is not None:
            out["previous_role"] = self.previous_role
        if self.reason is not None:
            out["reason"] = self.reason
        return out


class Ignored(Exception):
    """A verified delivery Marketer acknowledges and does not apply."""


def _id(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 128 else None


def _time(value: object) -> datetime:
    if isinstance(value, str):
        try:
            t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            t = None
        if t is not None:
            return t if t.tzinfo else t.replace(tzinfo=UTC)
    raise EventRefused(422, "time must be an RFC 3339 timestamp")


def parse(
    body: bytes, signature: str | None, secrets: list[str], *, now: float | None = None
) -> MemberEvent:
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
    if env.get("source") != SOURCE:
        raise EventRefused(422, f"source must be {SOURCE}")
    etype = env.get("type")
    if etype not in (*ACCOUNTS_MEMBER_TYPES, *ACCOUNTS_PERSON_TYPES):
        # A wildcard may one day carry an event Marketer has no rule for;
        # acknowledging it keeps the bus from retrying it.
        raise Ignored(f"unsupported event type {etype!r}")
    event_id, org_id = _id(env.get("id")), _id(env.get("orgid"))
    if event_id is None:
        raise EventRefused(422, "event id missing")
    if org_id is None:
        raise EventRefused(422, "orgid missing")
    data = env.get("data")
    if not isinstance(data, dict):
        raise EventRefused(422, "data missing")
    user_id, member_id, by = _id(data.get("userId")), _id(data.get("memberId")), _id(data.get("by"))
    data_org = _id(data.get("org"))
    role = previous_role = reason = None
    if etype == ERASED:
        # `org, userId, by`: ids only, no membership and no role.
        if not (user_id and by and data_org):
            raise EventRefused(422, "data needs org, userId and by")
        member_id = None
    else:
        if not (user_id and member_id and by and data_org):
            raise EventRefused(422, "data needs org, memberId, userId and by")
        role = data.get("role")
        if role not in ROLES:
            raise EventRefused(422, "data.role must be owner, admin or member")
        if etype == REMOVED:
            reason = data.get("reason")
            if reason not in REASONS:
                raise EventRefused(422, "data.reason must be removed or left")
        else:
            previous_role = data.get("previousRole")
            if previous_role not in ROLES:
                raise EventRefused(422, "data.previousRole must be owner, admin or member")
    subject = env.get("subject")
    m = PERSON_URN.match(subject) if isinstance(subject, str) else None
    if m is None:
        raise EventRefused(422, "subject must be urn:admetos:accounts:person:<id>")
    # A payload that disagrees with its own envelope names no one reliably.
    if data_org != org_id or m.group(1) != user_id:
        raise Ignored("data disagrees with the envelope")
    return MemberEvent(
        type=etype, event_id=event_id, org_id=org_id, subject=user_id, member_id=member_id,
        role=role, previous_role=previous_role, reason=reason, by=by, time=_time(env.get("time")),
        membership_version=read_membership_version(data.get("membershipVersion")),
    )
