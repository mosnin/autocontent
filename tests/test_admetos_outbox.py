"""Marketer's outbox of Admetos events (marketer.admetos_outbox), offline.

The delivery rules are a copy of the Admetos contracts' ``delivery.ts``; these
tests pin the copy to the contract's table. Envelopes are validated against
the JSON Schema generated from the contracts' ``EventEnvelope`` (vendored in
tests/fixtures/admetos.event.schema.json; regenerate with the contracts
package's ``schemas`` script), and their cards against the contract's card
shapes. The SQL paths (queue in the writer's transaction, claim, settle,
dead letter, redrive) run against real Postgres in
tests/integration/test_pg_admetos_outbox.py.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import jsonschema
import pytest

from marketer import admetos_bus, admetos_outbox as ob

SCHEMA = json.loads((Path(__file__).parent / "fixtures" / "admetos.event.schema.json").read_text())
AT = datetime(2026, 12, 13, 9, 30, tzinfo=UTC)
CID = "8c3c6a43-6f2b-4c1e-9d5e-2a1f0b6e7d11"


def _cfg() -> admetos_bus.BusConfig:
    return admetos_bus.BusConfig(issuer="https://accounts.test", client_id="marketer-web",
                                 client_secret="s", events_url="https://events.test", secret_key=b"")


# --------------------------------------------------------- delivery rules


@pytest.mark.parametrize(("status", "body", "verdict"), [
    (None, None, "retry"),
    (200, None, "published"), (202, None, "published"),
    (400, None, "dead"), (403, None, "dead"), (404, None, "dead"), (422, {"code": "hop_limit"}, "dead"),
    (429, {"code": "unlinked_budget"}, "dead"), (429, {"code": "rate_limited"}, "retry"), (429, None, "retry"),
    (401, None, "retry"), (408, None, "retry"), (409, None, "retry"), (425, None, "retry"),
    (500, None, "retry"), (503, None, "retry"),
])
def test_publish_verdict_matches_the_contract(status, body, verdict):
    assert ob.publish_verdict(status, body) == verdict


def test_retry_schedule_matches_the_contract():
    p = ob.DELIVERY_POLICY
    assert (p.max_attempts, p.base_delay_s, p.max_delay_s, p.lease_s, p.call_timeout_s) == (8, 30, 3600, 660, 10)
    assert [ob.retry_delay_s(n) for n in range(1, 9)] == [30, 60, 120, 240, 480, 960, 1920, 3600]
    assert ob.retry_delay_s(0) == 30
    assert ob.DEAD_LETTER_RETENTION.days == 30


# --------------------------------------------------------------- envelope


def _envelope(**kw):
    base = dict(name="campaign.created", kind="campaign", record_id=CID, at=AT, change="created",
                org_id="org_1", data=ob.campaign_data("Spring launch", "draft"))
    return ob.build_envelope(**{**base, **kw})


def test_envelope_matches_the_contract_schema():
    env = _envelope(traceparent=admetos_bus.traceparent())
    jsonschema.validate(env, SCHEMA)
    assert env["source"] == "adm://marketer"
    assert env["subject"] == f"urn:admetos:marketer:campaign:{CID}"
    assert env["type"] == "com.admetos.marketer.campaign.created"
    assert env["time"] == "2026-12-13T09:30:00Z"
    assert (env["actortype"], env["actorid"]) == ("system", "marketer")


def test_envelope_id_and_key_are_stable_for_one_change():
    a, b = _envelope(), _envelope()
    assert a["id"] == b["id"] and a["idempotencykey"] == b["idempotencykey"]
    assert len(a["id"]) == 26
    c = _envelope(name="campaign.updated", change="running@x")
    assert c["id"] != a["id"] and c["idempotencykey"] != a["idempotencykey"]


def test_every_event_type_is_in_marketers_namespace():
    for t in ob.EVENT_TYPES.values():
        assert t.startswith("com.admetos.marketer.")
        jsonschema.validate(_envelope() | {"type": t}, SCHEMA)
    assert [p["type"] for p in ob.PUBLISHES] == list(ob.EVENT_TYPES.values())


# ------------------------------------------------------------------ cards

STATES = {"work": {"open", "active", "done", "canceled"}}


@pytest.mark.parametrize(("status", "state"), [
    ("draft", "open"), ("running", "active"), ("paused", "open"), ("completed", "done"),
])
def test_campaign_card_is_work(status, state):
    assert ob.campaign_data("Spring launch", status) == {
        "object": {"is": "work", "title": "Spring launch", "state": state}}


def test_asset_cards_carry_a_title_and_the_campaign_they_belong_to():
    art = ob.article_data("How to rank", CID, "Spring launch")
    assert art["object"] == {"is": "document", "title": "How to rank"}
    assert art["links"] == [{"rel": "part_of", "urn": f"urn:admetos:marketer:campaign:{CID}",
                             "is": "work", "title": "Spring launch"}]
    vid = ob.video_data("Morning routine")
    assert vid == {"object": {"is": "file", "title": "Morning routine", "mediaType": "video/mp4"}}


def test_titles_are_clipped_to_the_card_limit():
    card = ob.campaign_data("x" * 500, "draft")["object"]
    assert len(card["title"]) == 200
    assert ob.article_data("")["object"]["title"] == "Untitled article"


def test_object_declarations_name_one_kind_each_on_marketer_sh():
    kinds = [o["kind"] for o in ob.OBJECTS]
    assert len(set(kinds)) == len(kinds)
    for o in ob.OBJECTS:
        assert o["url"].startswith("https://www.marketer.sh/") and o["url"].count("{id}") == 1
        assert o["is"] in {"work", "document", "file"}
    # Every URN kind Revenue already names a campaign by is declared.
    assert {"ad_campaign", "article", "video", "campaign"} <= set(kinds)


# ------------------------------------------------------------- one attempt


class Bus:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, dict]] = []

    async def send(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if url.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 300})
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


@pytest.fixture(autouse=True)
def _fresh_tokens():
    admetos_bus.reset_token_cache()
    yield
    admetos_bus.reset_token_cache()


async def test_publish_posts_the_envelope_with_a_publish_token():
    bus = Bus(httpx.Response(202, json={"accepted": 1}))
    env = _envelope(traceparent="00-" + "a" * 32 + "-" + "b" * 16 + "-01")
    out = await ob.publish(env, _cfg(), bus.send)
    assert out.kind == "published"
    token_call, post = bus.calls
    assert token_call[2]["data"]["scope"] == "events:publish"
    assert post[1] == "https://events.test/v1/events"
    assert post[2]["headers"]["authorization"] == "Bearer tok"
    assert json.loads(post[2]["content"]) == {"events": [env]}
    # The call continues the trace the change was made in.
    assert post[2]["headers"]["traceparent"].startswith("00-" + "a" * 32 + "-")


async def test_publish_reads_refusals_and_outages_as_the_contract_does():
    bus = Bus(httpx.Response(503), httpx.Response(422, json={"code": "cycle"}),
              httpx.ConnectError("down"), httpx.Response(401))
    env = _envelope()
    assert (await ob.publish(env, _cfg(), bus.send)).kind == "retry"
    dead = await ob.publish(env, _cfg(), bus.send)
    assert (dead.kind, dead.reason) == ("dead", "bus HTTP 422 cycle")
    down = await ob.publish(env, _cfg(), bus.send)
    assert (down.kind, down.reason) == ("retry", "bus unreachable: ConnectError")
    assert (await ob.publish(env, _cfg(), bus.send)).kind == "retry"
    # A 401 drops the cached token, so the next attempt mints a new one.
    assert not admetos_bus._tokens


async def test_a_refused_installation_is_a_dead_letter():
    async def send(method, url, **kw):
        return httpx.Response(400, json={"error": "invalid_grant"})

    out = await ob.publish(_envelope(), _cfg(), send)
    assert (out.kind, out.reason) == ("dead", "installation refused: invalid_grant")


def test_publishing_needs_the_bus_but_not_the_webhook_key(monkeypatch):
    from marketer import admetos

    monkeypatch.setattr(admetos, "config", lambda: None)
    assert ob.publish_config() is None


async def test_queue_writes_nothing_while_the_bus_is_off(monkeypatch):
    monkeypatch.setattr(ob, "publish_config", lambda: None)

    class NoDb:
        async def fetchrow(self, *a):
            return {"id": CID, "user_id": "u1", "name": "n", "status": "draft",
                    "created_at": AT, "updated_at": AT}

        async def fetchval(self, *a):
            raise AssertionError("must not look up an org")

        async def execute(self, *a):
            raise AssertionError("must not write")

    assert await ob.queue_campaign(NoDb(), CID, "campaign.created") is False


async def test_drain_is_a_no_op_while_the_bus_is_off(monkeypatch):
    monkeypatch.setattr(ob, "publish_config", lambda: None)
    assert await ob.drain() == {"published": 0, "retried": 0, "dropped": 0}
    assert await ob.safe_drain() == {"published": 0, "retried": 0, "dropped": 0}
