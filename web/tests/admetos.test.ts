// Sign in with Admetos, web half: the on/off gate, the authorization request,
// the sealed flow cookie, the callback's refusals, sign-out and back-channel
// forwarding. Offline: every network call goes to a fake fetch. Token
// verification itself is the backend's (tests/test_admetos.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { admetosConfig, isAdmetosEnabled, type AdmetosConfig } from "@/lib/admetos/config";
import {
  completeSignIn,
  endSessionUrl,
  forwardBackchannelLogout,
  openFlow,
  pkceChallenge,
  resetDiscoveryCache,
  safeReturnTo,
  sameOriginPath,
  sealFlow,
  startSignIn,
  fetchInTrace,
  traceIdOf,
  type Discovery,
} from "@/lib/admetos/flow";

const ISSUER = "https://accounts.admetos.test";
const API = "https://api.marketer.test";
const ENV = {
  ADMETOS_ISSUER: `${ISSUER}/`,
  ADMETOS_CLIENT_ID: "client_marketer_web",
  ADMETOS_CLIENT_SECRET: "test-client-secret-not-real",
  NEXT_PUBLIC_SITE_URL: "https://marketer.test",
  NEXT_PUBLIC_API_BASE_URL: API,
};
const config = admetosConfig(ENV) as AdmetosConfig;
const DISCOVERY: Discovery = {
  issuer: ISSUER,
  authorization_endpoint: `${ISSUER}/oauth2/authorize`,
  token_endpoint: `${ISSUER}/oauth2/token`,
  end_session_endpoint: `${ISSUER}/oauth2/end-session`,
};

type Call = { url: string; init?: RequestInit };

function fakeFetch(
  handlers: Record<string, (init?: RequestInit) => Response | Promise<Response>>,
): { fetch: typeof fetch; calls: Call[] } {
  const calls: Call[] = [];
  const impl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    const handler = handlers[url];
    if (!handler) throw new Error(`unexpected fetch ${url}`);
    return handler(init);
  }) as typeof fetch;
  return { fetch: impl, calls };
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function issuerHandlers(overrides: Record<string, (init?: RequestInit) => Response> = {}) {
  return {
    [`${ISSUER}/.well-known/openid-configuration`]: () => json(DISCOVERY),
    [`${ISSUER}/oauth2/token`]: () => json({ id_token: "id.tok.en", access_token: "acc.tok.en" }),
    [`${API}/api/v1/auth/admetos/session`]: () =>
      json({ session_token: "mks_x", expires_at: new Date(Date.now() + 864e5).toISOString() }),
    ...overrides,
  };
}

async function begin(returnTo: string | null = "/niches") {
  const { url, flowCookie } = await startSignIn({ config, discovery: DISCOVERY, returnTo });
  const flow = await openFlow(flowCookie, config.clientSecret);
  assert.ok(flow);
  return { url: new URL(url), flowCookie, flow };
}

// ------------------------------------------------------------------ config

test("off unless issuer, client id and client secret are all set", () => {
  assert.equal(isAdmetosEnabled({}), false);
  assert.equal(isAdmetosEnabled({ ...ENV, ADMETOS_CLIENT_SECRET: "" }), false);
  assert.equal(isAdmetosEnabled({ ...ENV, ADMETOS_CLIENT_ID: undefined }), false);
  assert.equal(isAdmetosEnabled({ ...ENV, ADMETOS_ISSUER: " " }), false);
  assert.equal(isAdmetosEnabled(ENV), true);
  assert.equal(config.issuer, ISSUER);
  assert.equal(config.audience, "urn:admetos:app:marketer");
  assert.equal(config.redirectUri, "https://marketer.test/api/auth/admetos/callback");
});

// ------------------------------------------------------------------ start

test("authorization request: code + PKCE S256 + state + nonce + resource", async () => {
  const { url, flow } = await begin();
  const q = url.searchParams;
  assert.equal(`${url.origin}${url.pathname}`, DISCOVERY.authorization_endpoint);
  assert.equal(q.get("response_type"), "code");
  assert.equal(q.get("client_id"), config.clientId);
  assert.equal(q.get("redirect_uri"), config.redirectUri);
  assert.equal(q.get("code_challenge_method"), "S256");
  assert.equal(q.get("code_challenge"), await pkceChallenge(flow.verifier));
  assert.equal(q.get("state"), flow.state);
  assert.equal(q.get("nonce"), flow.nonce);
  assert.equal(q.get("resource"), "urn:admetos:app:marketer");
  assert.deepEqual(q.get("scope")?.split(" "), ["openid", "profile", "email", "org:read"]);
  assert.ok(flow.state.length >= 43 && flow.nonce.length >= 43 && flow.verifier.length >= 43);
  assert.notEqual(flow.state, flow.nonce);
  assert.equal(flow.returnTo, "/niches");
});

test("return paths are same-origin only", () => {
  assert.equal(safeReturnTo("/ads?x=1"), "/ads?x=1");
  for (const bad of ["https://evil.test", "//evil.test", "/\\evil.test", "", null, "niches", "/a\nb"]) {
    assert.equal(safeReturnTo(bad), "/home");
  }
});

test("an absolute URL on our own origin comes back as a path (OAuth consent)", () => {
  const origin = "https://marketer.test";
  const authorize = "https://marketer.test/oauth/authorize?client_id=c&state=s";
  assert.equal(safeReturnTo(sameOriginPath(authorize, origin)), "/oauth/authorize?client_id=c&state=s");
  for (const other of ["https://evil.test/oauth/authorize", "http://marketer.test/x", "https://marketer.test.evil.test/"]) {
    assert.equal(safeReturnTo(sameOriginPath(other, origin)), "/home");
  }
  assert.equal(sameOriginPath("/ads", origin), "/ads");
  assert.equal(sameOriginPath(null, origin), null);
});

test("flow cookie: tampered, wrong key, or expired opens to nothing", async () => {
  const { flowCookie } = await begin();
  const [iv, ct] = flowCookie.split(".");
  const flipped = `${iv}.${ct.slice(0, -2)}${ct.at(-2) === "A" ? "B" : "A"}${ct.slice(-1)}`;
  assert.equal(await openFlow(flipped, config.clientSecret), null);
  assert.equal(await openFlow(flowCookie, "another-secret"), null);
  assert.equal(await openFlow("garbage", config.clientSecret), null);
  assert.equal(await openFlow(undefined, config.clientSecret), null);
  const old = await sealFlow(
    { state: "s", nonce: "n", verifier: "v", returnTo: "/" },
    config.clientSecret,
    600,
    Date.now() - 601_000,
  );
  assert.equal(await openFlow(old, config.clientSecret), null);
});

// ------------------------------------------------------------------ complete

test("callback: a full sign-in exchanges the code with resource and hands the nonce to the backend", async () => {
  resetDiscoveryCache();
  const { flowCookie, flow } = await begin();
  const { fetch, calls } = fakeFetch(issuerHandlers());
  const result = await completeSignIn({
    config,
    query: new URLSearchParams({ code: "c0de", state: flow.state }),
    flowCookie,
    fetchImpl: fetch,
  });
  assert.equal(result.ok, true);
  assert.ok(result.ok && result.sessionToken === "mks_x" && result.returnTo === "/niches");

  const exchange = calls.find((c) => c.url === DISCOVERY.token_endpoint);
  assert.ok(exchange);
  const form = new URLSearchParams(String(exchange.init?.body));
  assert.equal(form.get("grant_type"), "authorization_code");
  assert.equal(form.get("code"), "c0de");
  assert.equal(form.get("code_verifier"), flow.verifier);
  assert.equal(form.get("redirect_uri"), config.redirectUri);
  assert.equal(form.get("resource"), "urn:admetos:app:marketer");
  const basic = (exchange.init?.headers as Record<string, string>).authorization;
  assert.equal(basic, `Basic ${btoa(`${config.clientId}:${config.clientSecret}`)}`);

  const backend = calls.find((c) => c.url.endsWith("/api/v1/auth/admetos/session"));
  assert.ok(backend);
  assert.deepEqual(JSON.parse(String(backend.init?.body)), {
    id_token: "id.tok.en",
    access_token: "acc.tok.en",
    nonce: flow.nonce,
  });
  assert.equal((backend.init?.headers as Record<string, string>).authorization, basic);
});

test("every outbound Admetos call carries a fresh W3C traceparent", async () => {
  resetDiscoveryCache();
  const { flowCookie, flow } = await begin();
  const { fetch, calls } = fakeFetch(issuerHandlers());
  await completeSignIn({
    config,
    query: new URLSearchParams({ code: "c0de", state: flow.state }),
    flowCookie,
    fetchImpl: fetch,
  });
  assert.ok(calls.length >= 3);
  const seen = new Set<string>();
  for (const c of calls) {
    const tp = (c.init?.headers as Record<string, string>).traceparent;
    assert.match(tp, /^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/, c.url);
    seen.add(tp);
  }
  assert.equal(seen.size, calls.length);
});

test("a callback that arrives with a traceparent continues it on every call, each a new span", async () => {
  resetDiscoveryCache();
  const { flowCookie, flow } = await begin();
  const { fetch, calls } = fakeFetch(issuerHandlers());
  const inbound = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01";
  await completeSignIn({
    config,
    query: new URLSearchParams({ code: "c0de", state: flow.state }),
    flowCookie,
    fetchImpl: fetchInTrace(inbound, fetch),
  });
  assert.ok(calls.length >= 3);
  const spans = new Set<string>();
  for (const c of calls) {
    const tp = (c.init?.headers as Record<string, string>).traceparent;
    assert.equal(traceIdOf(tp), "4bf92f3577b34da6a3ce929d0e0e4736", c.url);
    spans.add(tp.split("-")[2]!);
  }
  assert.equal(spans.has("00f067aa0ba902b7"), false);
  assert.equal(spans.size, calls.length);
  assert.equal(fetchInTrace("garbage", fetch), fetch);
});

test("callback refusals happen before any network call", async () => {
  const { flowCookie, flow } = await begin();
  const cases: [URLSearchParams, string | undefined, string][] = [
    [new URLSearchParams({ code: "c", state: "not-the-state" }), flowCookie, "state_mismatch"],
    [new URLSearchParams({ code: "c" }), flowCookie, "state_mismatch"],
    [new URLSearchParams({ code: "c", state: flow.state }), undefined, "flow_invalid"],
    [new URLSearchParams({ error: "access_denied", state: flow.state }), flowCookie, "provider_error"],
    [new URLSearchParams({ state: flow.state }), flowCookie, "code_missing"],
  ];
  for (const [query, cookie, reason] of cases) {
    const { fetch, calls } = fakeFetch({});
    const result = await completeSignIn({ config, query, flowCookie: cookie, fetchImpl: fetch });
    assert.deepEqual(result, { ok: false, reason });
    assert.equal(calls.length, 0);
  }
});

test("callback: a discovery document naming another issuer is refused", async () => {
  resetDiscoveryCache();
  const { flowCookie, flow } = await begin();
  const { fetch, calls } = fakeFetch(
    issuerHandlers({
      [`${ISSUER}/.well-known/openid-configuration`]: () =>
        json({ ...DISCOVERY, issuer: "https://evil.test" }),
    }),
  );
  const result = await completeSignIn({
    config,
    query: new URLSearchParams({ code: "c", state: flow.state }),
    flowCookie,
    fetchImpl: fetch,
  });
  assert.deepEqual(result, { ok: false, reason: "discovery_issuer_mismatch" });
  assert.ok(!calls.some((c) => c.url === DISCOVERY.token_endpoint));
  resetDiscoveryCache();
});

test("callback: missing tokens and backend refusals end the sign-in", async () => {
  const cases: [Record<string, () => Response>, string][] = [
    [{ [`${ISSUER}/oauth2/token`]: () => json({ error: "invalid_grant" }, 400) }, "token_exchange_failed"],
    [{ [`${ISSUER}/oauth2/token`]: () => json({ id_token: "x" }) }, "no_access_token"],
    [{ [`${ISSUER}/oauth2/token`]: () => json({ access_token: "x" }) }, "no_id_token"],
    [
      { [`${API}/api/v1/auth/admetos/session`]: () => json({ detail: "sign_in_refused" }, 403) },
      "backend_refused",
    ],
    [
      {
        [`${API}/api/v1/auth/admetos/session`]: () =>
          json({ detail: "account_linked_elsewhere" }, 403),
      },
      "account_linked_elsewhere",
    ],
  ];
  for (const [overrides, reason] of cases) {
    resetDiscoveryCache();
    const { flowCookie, flow } = await begin();
    const { fetch } = fakeFetch(issuerHandlers(overrides));
    const result = await completeSignIn({
      config,
      query: new URLSearchParams({ code: "c", state: flow.state }),
      flowCookie,
      fetchImpl: fetch,
    });
    assert.deepEqual(result, { ok: false, reason });
  }
});

// ------------------------------------------------------------------ sign-out + back-channel

test("sign-out continues to the issuer's end-session endpoint", () => {
  const url = new URL(endSessionUrl(config, DISCOVERY));
  assert.equal(`${url.origin}${url.pathname}`, DISCOVERY.end_session_endpoint);
  assert.equal(url.searchParams.get("post_logout_redirect_uri"), "https://marketer.test/");
  assert.equal(endSessionUrl(config, null), "https://marketer.test/");
});

test("back-channel logout is forwarded with client authentication", async () => {
  const target = `${API}/api/v1/auth/admetos/backchannel-logout`;
  assert.equal(await forwardBackchannelLogout(config, null, fakeFetch({}).fetch), 400);

  const ok = fakeFetch({ [target]: () => json({ revoked: 1 }) });
  assert.equal(await forwardBackchannelLogout(config, "lo.go.ut", ok.fetch), 200);
  assert.deepEqual(JSON.parse(String(ok.calls[0].init?.body)), { logout_token: "lo.go.ut" });
  assert.match((ok.calls[0].init?.headers as Record<string, string>).authorization, /^Basic /);

  const refused = fakeFetch({ [target]: () => json({ detail: "invalid_request" }, 400) });
  assert.equal(await forwardBackchannelLogout(config, "replayed", refused.fetch), 400);

  const down = fakeFetch({ [target]: () => json({}, 502) });
  assert.equal(await forwardBackchannelLogout(config, "lo.go.ut", down.fetch), 503);
});
