from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from marketer.revenue.claims import Check, proof
from marketer.revenue.sources import SourceRefused

NOW = datetime(2026, 7, 8, 12, tzinfo=UTC)
FAIL = {
    "failed_build": "v1",
    "failed_at": NOW - timedelta(hours=2),
    "criterion": "restore original evidence",
    "environment": "preview",
}
CHANGE = Check("symbolic", FAIL["criterion"], "preview", "v2", NOW - timedelta(hours=1), True)
TEST = replace(CHANGE, source="poggle", at=NOW)


def test_requires_independent_test_on_exact_repair():
    assert proof(FAIL, CHANGE, TEST, NOW)
    assert not proof(FAIL, CHANGE, TEST, NOW + timedelta(hours=25))


@pytest.mark.parametrize(
    "patch",
    [
        {"criterion": "export file"},
        {"environment": "production"},
        {"build": "v3"},
        {"source": "symbolic"},
        {"passed": False},
        {"at": FAIL["failed_at"]},
    ],
)
def test_unrelated_or_older_pass_never_clears_a_failure(patch):
    assert not proof(FAIL, CHANGE, replace(TEST, **patch), NOW)


def test_rejects_future_evidence():
    with pytest.raises(SourceRefused):
        proof(FAIL, CHANGE, replace(TEST, at=NOW + timedelta(seconds=1)), NOW)
