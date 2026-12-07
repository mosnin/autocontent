"""Contract pin: Marketer consumes exactly the deal events Scalar publishes.

tests/fixtures/scalar/deal_events.json is the output of Scalar's own
publisher (src/lib/admetos/objects.ts buildEnvelope + dealEventData), run by
scripts/scalar_deal_events.mts with fixed inputs. When a Scalar checkout is
present (SCALAR_REPO, default ../Sicarii) and node is available, the fixture
is regenerated from it and must match byte for byte, so a change to Scalar's
envelope fails here before it fails in production. Either way, every event
in the fixture must parse into the outcome Marketer means to record.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from marketer import admetos_bus
from marketer.revenue.sources import ScalarSource, SourceRefused

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "scalar" / "deal_events.json"
SCRIPT = ROOT / "scripts" / "scalar_deal_events.mts"
SCALAR = Path(os.environ.get("SCALAR_REPO", ROOT.parent / "Sicarii"))
PUBLISHER = SCALAR / "src" / "lib" / "admetos" / "objects.ts"
SECRET = "whsec_pin"


def _events() -> dict:
    return json.loads(FIXTURE.read_text())


def _parse(env: dict):
    body = json.dumps(env).encode()
    sig = admetos_bus.sign_webhook(SECRET, body, now=1_800_000_000)
    return ScalarSource().parse(body, sig, [SECRET], now=1_800_000_000 + 5)


@pytest.mark.skipif(not PUBLISHER.is_file() or shutil.which("npx") is None,
                    reason="no Scalar checkout or node here; the vendored fixture still runs below")
def test_fixture_is_what_scalar_publishes_today():
    out = subprocess.run(
        ["npx", "--yes", "tsx", str(SCRIPT)], cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "SCALAR_REPO": str(SCALAR)}, timeout=180, check=True,
    )
    assert json.loads(out.stdout) == _events(), (
        "Scalar's deal event shape changed: rerun scripts/scalar_deal_events.mts into "
        "tests/fixtures/scalar/deal_events.json and update ScalarSource to match")


def test_scalar_publishes_only_the_types_marketer_subscribes_to():
    types = {e["type"] for e in _events().values()}
    assert types == set(admetos_bus.CONSUMED_EVENT_TYPES)
    if PUBLISHER.is_file():
        src = PUBLISHER.read_text()
        for t in admetos_bus.CONSUMED_EVENT_TYPES:
            assert f'"deal.{t.rsplit(".", 1)[1]}": `com.admetos.${{SCALAR_APP_ID}}.deal.' in src


def test_a_won_deal_becomes_a_signed_creditable_outcome():
    env = _events()["won"]
    out = _parse(env)
    assert out.source == "scalar" and out.state == "won"
    assert out.source_ref == env["subject"] == "urn:admetos:scalar:deal:deal_1"
    assert out.subject == "urn:admetos:scalar:contact:cnt_ada"  # the about/person link
    assert out.value_minor == 1_250_000 and out.currency == "USD"  # minor units, exponent 2
    assert out.not_creditable is None
    assert out.title == "Ada Lovelace in Enterprise"
    assert out.org_id == "org_acme" and out.event_id == env["id"]
    assert out.evidence_level == "signed_source"
    assert out.closed_at == out.observed_at


def test_a_deal_without_an_amount_is_kept_but_not_creditable():
    env = _events()["won_without_amount"]
    assert env["data"]["amount"] is None and env["data"]["currency"] is None
    out = _parse(env)
    assert out.state == "won"
    assert out.value_minor is None and out.currency is None
    assert out.not_creditable == "no_amount"


def test_a_lost_deal_keeps_its_value():
    out = _parse(_events()["lost"])
    assert out.state == "lost"
    assert out.value_minor == 90_000 and out.currency == "EUR"


def test_a_currency_with_another_exponent_is_scaled_or_set_aside():
    out = _parse(_events()["won_in_yen"])
    # JPY has no minor unit; Marketer does not count it, so it is kept as is
    # and marked, never converted at a made-up rate.
    assert out.not_creditable == "currency_unsupported"
    assert out.value_minor == 150_000 and out.currency == "JPY"


def test_the_card_state_must_agree_with_the_event_type():
    env = json.loads(json.dumps(_events()["won"]))
    env["data"]["object"]["state"] = "canceled"
    with pytest.raises(SourceRefused) as e:
        _parse(env)
    assert e.value.status == 422


def test_another_app_cannot_pass_as_scalar():
    env = json.loads(json.dumps(_events()["won"]))
    env["source"] = "adm://marketer"
    with pytest.raises(SourceRefused):
        _parse(env)
