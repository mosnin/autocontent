"""The Admetos agent a request acts for, if any.

An agent's Admetos token acts on a person's account (``backend.auth``), so
``user_id`` alone says whose records they are, never who made them. The
auth layer binds the agent here for the request; the repos that create
campaigns, jobs, articles, image posts, Studio assets and ad campaigns
record it on the row (``agent_id``, migration 0055), the spend ledger
copies it from the piece a charge is for, and the ad actions log records
the agent as the actor. Background workers never bind one: what they do
is attributed through the rows they work on.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Agent:
    id: str
    name: str


_current: ContextVar[Agent | None] = ContextVar("marketer_acting_agent", default=None)


def bind(agent_id: str | None, agent_name: str | None = None) -> None:
    """Set (or clear) the acting agent for the rest of this request."""
    _current.set(Agent(id=agent_id, name=agent_name or "") if agent_id else None)


def current() -> Agent | None:
    return _current.get()


def current_id() -> str | None:
    agent = _current.get()
    return agent.id if agent else None
