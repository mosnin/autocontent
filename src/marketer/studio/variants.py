"""Grade an asset's variants on recorded numbers, and nothing else.

An asset can have variants (``studio_assets.variant_of``). A variant is
measured where Marketer already measures: once it is used in a posted video
(``studio_assets.job_id``), the latest ``post_metrics`` sample for that post
is its reading. Exposures are the platform's impressions, or its views when
it reports no impressions; responses are likes, comments, shares and saves.

The verdict is a comparison of response rates, and only these rules make it:

* A variant counts only with at least ``MIN_EXPOSURES`` exposures and a
  reading that makes sense (responses between zero and exposures). Below
  that it is ``undecided``: a small sample says nothing.
* With fewer than two counted variants, every variant is ``undecided``.
* The leader is the counted variant with the highest response rate. Another
  counted variant is ``losing`` when a two-proportion z test puts the leader
  ahead of it at ``Z_WINNING`` or more (95 percent, two sided).
* The leader is ``winning`` only when every other counted variant is losing;
  otherwise it is ``undecided`` too.

Breeding new variants from a winner (prompt mutation from top performers) is
not built. The seam is here: ``grade`` names the winner, and a breeder reads
the winning asset's prompt from ``studio_assets`` and generates through the
same Studio port with ``variant_of`` set to the base asset.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

Verdict = Literal["winning", "losing", "undecided"]

MIN_EXPOSURES = 1000
Z_WINNING = 1.96


@dataclass(frozen=True)
class Reading:
    asset_id: str
    exposures: int | None
    responses: int | None


def counted(r: Reading) -> bool:
    return (
        r.exposures is not None and r.responses is not None
        and r.exposures >= MIN_EXPOSURES and 0 <= r.responses <= r.exposures
    )


def z_score(a: Reading, b: Reading) -> float:
    """How far a's response rate is above b's, in pooled standard errors."""
    assert a.exposures and b.exposures and a.responses is not None and b.responses is not None
    p = (a.responses + b.responses) / (a.exposures + b.exposures)
    se = math.sqrt(p * (1 - p) * (1 / a.exposures + 1 / b.exposures))
    if se == 0:
        return 0.0
    return (a.responses / a.exposures - b.responses / b.exposures) / se


def grade(readings: list[Reading]) -> dict[str, Verdict]:
    out: dict[str, Verdict] = {r.asset_id: "undecided" for r in readings}
    live = [r for r in readings if counted(r)]
    if len(live) < 2:
        return out
    # Rates compared exactly (cross-multiplied integers), so a tie is a tie.
    leader = live[0]
    for r in live[1:]:
        if r.responses * leader.exposures > leader.responses * r.exposures:  # type: ignore[operator]
            leader = r
    others = [r for r in live if r is not leader]
    for r in others:
        if z_score(leader, r) >= Z_WINNING:
            out[r.asset_id] = "losing"
    if all(out[r.asset_id] == "losing" for r in others):
        out[leader.asset_id] = "winning"
    return out


def reading_from_post_metrics(asset_id: str, row: dict | None) -> Reading:
    """A reading from the latest post_metrics sample (None: not measured yet)."""
    if row is None:
        return Reading(asset_id, None, None)
    exposures = row.get("impressions")
    if exposures is None:
        exposures = row.get("views")
    parts = [row.get(k) for k in ("likes", "comments", "shares", "saves")]
    responses = None if all(p is None for p in parts) else sum(int(p or 0) for p in parts)
    return Reading(asset_id, None if exposures is None else int(exposures), responses)


__all__ = ["MIN_EXPOSURES", "Z_WINNING", "Reading", "Verdict", "counted", "grade",
           "reading_from_post_metrics", "z_score"]
