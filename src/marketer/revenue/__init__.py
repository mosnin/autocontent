"""Revenue: proof of which campaigns produce closed revenue.

The fourth product in the suite, carried over from Callix. It answers the
question every other product's spend depends on: which consented campaign
touches connect to deals that actually closed, with the evidence behind each
answer and an auditable policy over what may happen next.

- ``contracts``: the records (consent, touch, outcome, run) and the URN rules.
- ``engine``: attribution, reconciliation, cohort guards, campaign proof and
  conversion policy. Pure functions.
- ``capture``: the allowlist for what a touch may carry.
- ``sources``: where outcomes come from (the API, and Scalar over the
  Admetos event bus). Provider-neutral: Marketer never owns the CRM.
"""
from __future__ import annotations

from .contracts import ENGINE_VERSION, Policy
from .engine import attribute, campaign_proof, evaluate_conversion, guard_cohort, reconcile

__all__ = [
    "ENGINE_VERSION",
    "Policy",
    "attribute",
    "campaign_proof",
    "evaluate_conversion",
    "guard_cohort",
    "reconcile",
]
