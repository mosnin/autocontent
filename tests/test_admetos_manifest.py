"""The Admetos app manifest served at /.well-known/admetos-app.json.

Validated against the JSON Schema generated from `@admetos/contracts`
`AppManifest` (vendored in tests/fixtures; regenerate with the contracts
package's `schemas` script when the contract changes), plus the rules the
schema cannot express (https only, openid required, `manifestProblems`), and
cross-checked against the routes and app id this repo actually serves."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

import jsonschema

from marketer import admetos

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "web" / "public" / ".well-known" / "admetos-app.json"
SCHEMA = Path(__file__).parent / "fixtures" / "admetos.app.schema.json"
ROUTES = ROOT / "web" / "app" / "api" / "auth" / "admetos"


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text())


def test_manifest_matches_the_contract_schema():
    jsonschema.validate(_manifest(), json.loads(SCHEMA.read_text()))


def test_manifest_contract_refinements():
    m = _manifest()
    auth = m["auth"]
    urls = [m["homepage"], m["publisher"]["url"], *auth["redirectUris"],
            *auth.get("postLogoutRedirectUris", [])]
    if "backchannelLogoutUri" in auth:
        urls.append(auth["backchannelLogoutUri"])
    assert all(urlparse(u).scheme == "https" for u in urls)
    assert "openid" in auth["scopes"]
    # manifestProblems: the back-channel host matches a redirect host.
    hosts = {urlparse(u).netloc for u in auth["redirectUris"]}
    assert urlparse(auth["backchannelLogoutUri"]).netloc in hosts
    # manifestProblems: subscribing needs events:subscribe, publishing needs
    # events:publish, and every published type is in Marketer's namespace.
    events = m["events"]
    assert events["publishes"] and "events:publish" in auth["scopes"]
    assert all(p["type"].startswith(f"com.admetos.{m['id']}.") for p in events["publishes"])
    assert events["subscribes"] and "events:subscribe" in auth["scopes"]
    # manifestProblems: agent scopes come from auth.scopes and are never a
    # person's.
    person = {"openid", "profile", "email", "offline_access", "org:admin"}
    for s in auth["agents"]["scopes"]:
        assert s in auth["scopes"] and s not in person
    # manifestProblems: the noun claim is a claim and only it, and claim
    # events need it declared (ADR 0030). Each object URL is an https
    # template with exactly one {id}, on a host the app answers on.
    objects = m.get("objects", [])
    assert all((o["is"] == "claim") == (o["kind"] == "claim") for o in objects)
    assert len({o["kind"] for o in objects}) == len(objects)
    hosts = {urlparse(u).netloc for u in [m["homepage"], *auth["redirectUris"]]}
    for o in objects:
        assert o["url"].startswith("https://") and o["url"].count("{id}") == 1, o["kind"]
        assert urlparse(o["url"].replace("{id}", "x")).netloc in hosts, o["kind"]
    if any(p["type"].endswith((".claim.made", ".claim.graded")) for p in events["publishes"]):
        assert any(o["kind"] == "claim" for o in objects)
    # toolDeclarationProblems: facts named once; a read declares no reach or
    # undo; an inverse or observer call is one of the app's own tools.
    tools = {t["name"]: t for t in m.get("mcp", {}).get("tools", [])}
    for t in tools.values():
        names = [f["name"] for f in t.get("facts", [])]
        assert len(set(names)) == len(names), t["name"]
        if t["effect"] == "read":
            assert "cardinality" not in t and "compensation" not in t, t["name"]
        if "recipients" in t.get("cardinality", {}):
            assert t["effect"] == "external", t["name"]
        comp = t.get("compensation")
        if isinstance(comp, dict):
            assert tools.get(comp["tool"], {}).get("effect") in ("write", "destructive"), t["name"]
        if "observe" in t:
            assert tools.get(t["observe"]["tool"], {}).get("effect") == "read", t["name"]


def test_manifest_matches_this_app():
    m = _manifest()
    assert m["id"] == admetos.APP_ID
    assert admetos.APP_AUDIENCE == f"urn:admetos:app:{m['id']}"
    paths = {urlparse(u).path for u in m["auth"]["redirectUris"]}
    assert paths == {"/api/auth/admetos/callback"}
    assert urlparse(m["auth"]["backchannelLogoutUri"]).path == "/api/auth/admetos/backchannel-logout"
    for route in ("callback", "backchannel-logout", "login", "logout"):
        assert (ROUTES / route / "route.ts").is_file(), route
    # email is what lets an existing account be linked by verified address.
    assert {"openid", "email"} <= set(m["auth"]["scopes"])


def test_manifest_subscribes_to_exactly_what_marketer_consumes():
    from marketer import admetos_bus

    subs = _manifest()["events"]["subscribes"]
    assert [(s["filter"], urlparse(s["endpoint"]).path) for s in subs] == list(admetos_bus.SUBSCRIPTIONS)
    for s in subs:
        assert urlparse(s["endpoint"]).netloc == urlparse(_manifest()["homepage"]).netloc
    # The web app forwards those marketer.sh paths to the API untouched.
    config = (ROOT / "web" / "next.config.js").read_text()
    for _filter, path in admetos_bus.SUBSCRIPTIONS:
        assert f'source: "{path}"' in config, path


def test_member_filter_covers_exactly_the_member_types():
    from marketer import admetos_bus

    prefix = admetos_bus.ACCOUNTS_MEMBER_FILTER.removesuffix("*")
    assert all(t.startswith(prefix) for t in admetos_bus.ACCOUNTS_MEMBER_TYPES)
    prefix = admetos_bus.ACCOUNTS_PERSON_FILTER.removesuffix("*")
    assert admetos_bus.ACCOUNTS_PERSON_TYPES == ("com.admetos.accounts.person.erased",)
    assert all(t.startswith(prefix) for t in admetos_bus.ACCOUNTS_PERSON_TYPES)


def test_manifest_publishes_exactly_what_marketer_queues():
    from marketer import admetos_outbox

    m = _manifest()
    assert m["events"]["publishes"] == [dict(p) for p in admetos_outbox.PUBLISHES]
    assert {p["type"] for p in m["events"]["publishes"]} == set(admetos_outbox.EVENT_TYPES.values())


def test_manifest_objects_open_pages_the_app_serves():
    from marketer import admetos_outbox

    objects = _manifest()["objects"]
    assert objects == [dict(o) for o in admetos_outbox.OBJECTS]
    app = ROOT / "web" / "app" / "(app)"
    for o in objects:
        path = urlparse(o["url"].replace("{id}", "x")).path.strip("/").split("/")
        assert path[-1] == "x", o["kind"]
        page = app.joinpath(*path[:-1], "[id]", "page.tsx")
        assert page.is_file(), f"{o['kind']}: {page}"
