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
    # manifestProblems: subscribing needs events:subscribe; Marketer
    # publishes nothing, so it does not ask for events:publish.
    events = m["events"]
    assert not events["publishes"] and "events:publish" not in auth["scopes"]
    assert events["subscribes"] and "events:subscribe" in auth["scopes"]
    # manifestProblems: agent scopes come from auth.scopes and are never a
    # person's.
    person = {"openid", "profile", "email", "offline_access", "org:admin"}
    for s in auth["agents"]["scopes"]:
        assert s in auth["scopes"] and s not in person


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
