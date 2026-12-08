import { ADMETOS_SCOPES, FLOW_TTL_SECONDS, type AdmetosConfig } from "./config";

/**
 * The relying-party flow, free of Next.js so every refusal is testable offline:
 *
 *   start     state + nonce + PKCE S256 verifier sealed into a short-lived
 *             cookie; the authorization URL carries `resource`.
 *   complete  state check, code exchange (`resource` again), then the tokens
 *             go to the backend, which verifies the ID token (nonce, azp) and
 *             the access token (at+jwt, app audience, one org, same sub),
 *             links or creates the account, and returns an opaque session.
 *
 * The backend is the single token verifier (marketer/admetos.py); this side
 * never trusts a token it has not handed to it. Server-to-server calls
 * authenticate with the web client's own id and secret (HTTP Basic), so no
 * extra shared secret exists.
 */

export class AdmetosError extends Error {
  constructor(public readonly reason: string) {
    super(reason);
    this.name = "AdmetosError";
  }
}

type FetchLike = typeof fetch;
const HTTP_TIMEOUT_MS = 10_000;

const TRACEPARENT = /^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$/;

/** The trace id a valid traceparent names (version 00, non-zero ids), or null. */
export function traceIdOf(value: string | null | undefined): string | null {
  const m = TRACEPARENT.exec((value ?? "").trim().toLowerCase());
  return m && /[^0]/.test(m[1]!) && /[^0]/.test(m[2]!) ? m[1]! : null;
}

/**
 * W3C trace context for one outbound call, so Admetos can join our hop to its
 * trace: a new span of `parent`'s trace when it is valid, otherwise a new trace.
 */
export function traceparent(parent?: string | null): string {
  const hex = (n: number) =>
    Array.from(crypto.getRandomValues(new Uint8Array(n)), (b) => b.toString(16).padStart(2, "0")).join("");
  return `00-${traceIdOf(parent) ?? hex(16)}-${hex(8)}-01`;
}

/**
 * `fetch` for work done on behalf of a request that arrived with `parent`
 * (the issuer's redirect or back-channel call): each call goes out as a new
 * span of that trace in place of a fresh one. Unchanged when `parent` is not
 * a valid traceparent.
 */
export function fetchInTrace(parent: string | null | undefined, f: FetchLike = fetch): FetchLike {
  if (!traceIdOf(parent)) return f;
  return (input, init) =>
    f(input, { ...init, headers: { ...Object.fromEntries(new Headers(init?.headers)), traceparent: traceparent(parent) } });
}

// ----------------------------------------------------------------- encoding

function b64url(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64url(value: string): Uint8Array<ArrayBuffer> {
  const b64 = value.replace(/-/g, "+").replace(/_/g, "/");
  const bin = atob(b64 + "=".repeat((4 - (b64.length % 4)) % 4));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

export function randomToken(bytes = 32): string {
  return b64url(crypto.getRandomValues(new Uint8Array(bytes)));
}

export async function pkceChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return b64url(new Uint8Array(digest));
}

export function constantTimeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

/** A same-origin path, or the fallback. Refuses `//host`, `/\host`, absolute URLs. */
/**
 * An absolute URL on this app's own origin, as a path. The OAuth consent
 * screen (backend/routes/oauth.py) sends signed-out visitors to
 * `/sign-in?redirect_url=<absolute authorize URL>`; Clerk accepts that, and
 * this keeps Admetos bringing them back too. Anything else is returned as is
 * for safeReturnTo to judge.
 */
export function sameOriginPath(value: string | null | undefined, origin: string): string | null {
  if (!value || !/^https?:\/\//i.test(value)) return value ?? null;
  try {
    const url = new URL(value);
    if (url.origin !== new URL(origin).origin) return value;
    return `${url.pathname}${url.search}`;
  } catch {
    return value;
  }
}

export function safeReturnTo(value: string | null | undefined, fallback = "/home"): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.includes("\\")) {
    return fallback;
  }
  if (/[\u0000-\u001f]/.test(value)) return fallback;
  return value;
}

// ----------------------------------------------------------------- flow cookie

export interface FlowState {
  state: string;
  nonce: string;
  verifier: string;
  returnTo: string;
}

// AES-256-GCM keyed from the client secret, domain-separated so the key is
// never the secret itself. Authenticated: a planted or edited cookie (login
// CSRF with an attacker's state and verifier) fails to open.
async function flowKey(clientSecret: string): Promise<CryptoKey> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(`marketer:admetos:flow:v1:${clientSecret}`),
  );
  return crypto.subtle.importKey("raw", digest, "AES-GCM", false, ["encrypt", "decrypt"]);
}

export async function sealFlow(
  flow: FlowState,
  clientSecret: string,
  ttlSeconds: number,
  now = Date.now(),
): Promise<string> {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const exp = Math.floor(now / 1000) + ttlSeconds;
  const plaintext = new TextEncoder().encode(JSON.stringify({ v: flow, exp }));
  const ciphertext = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv },
    await flowKey(clientSecret),
    plaintext,
  );
  return `${b64url(iv)}.${b64url(new Uint8Array(ciphertext))}`;
}

export async function openFlow(
  value: string | undefined,
  clientSecret: string,
  now = Date.now(),
): Promise<FlowState | null> {
  if (!value) return null;
  try {
    const [iv, ciphertext] = value.split(".");
    if (!iv || !ciphertext) return null;
    const plaintext = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: fromB64url(iv) },
      await flowKey(clientSecret),
      fromB64url(ciphertext),
    );
    const { v, exp } = JSON.parse(new TextDecoder().decode(plaintext)) as {
      v: FlowState;
      exp: number;
    };
    if (typeof exp !== "number" || exp <= Math.floor(now / 1000)) return null;
    if (!v || typeof v.state !== "string" || typeof v.nonce !== "string") return null;
    if (typeof v.verifier !== "string") return null;
    return v;
  } catch {
    return null;
  }
}

// ----------------------------------------------------------------- discovery

export interface Discovery {
  issuer: string;
  authorization_endpoint: string;
  token_endpoint: string;
  end_session_endpoint?: string;
}

const DISCOVERY_TTL_MS = 10 * 60 * 1000;
const discoveryCache = new Map<string, { at: number; value: Discovery }>();

export function resetDiscoveryCache(): void {
  discoveryCache.clear();
}

function isUrl(value: unknown): value is string {
  if (typeof value !== "string") return false;
  try {
    const u = new URL(value);
    return u.protocol === "https:" || u.protocol === "http:";
  } catch {
    return false;
  }
}

/** OIDC Discovery 4.3: the document must name the issuer we asked. */
export async function discover(issuer: string, fetchImpl: FetchLike = fetch): Promise<Discovery> {
  const hit = discoveryCache.get(issuer);
  if (hit && Date.now() - hit.at < DISCOVERY_TTL_MS) return hit.value;
  let doc: Record<string, unknown>;
  try {
    const res = await fetchImpl(`${issuer}/.well-known/openid-configuration`, {
      headers: { accept: "application/json", traceparent: traceparent() },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
    });
    if (!res.ok) throw new AdmetosError("discovery_failed");
    doc = (await res.json()) as Record<string, unknown>;
  } catch (e) {
    if (e instanceof AdmetosError) throw e;
    throw new AdmetosError("discovery_failed");
  }
  if (typeof doc.issuer !== "string" || doc.issuer.replace(/\/+$/, "") !== issuer) {
    throw new AdmetosError("discovery_issuer_mismatch");
  }
  if (!isUrl(doc.authorization_endpoint) || !isUrl(doc.token_endpoint)) {
    throw new AdmetosError("discovery_invalid");
  }
  const value: Discovery = {
    issuer,
    authorization_endpoint: doc.authorization_endpoint,
    token_endpoint: doc.token_endpoint,
    end_session_endpoint: isUrl(doc.end_session_endpoint) ? doc.end_session_endpoint : undefined,
  };
  discoveryCache.set(issuer, { at: Date.now(), value });
  return value;
}

// ----------------------------------------------------------------- start

export async function startSignIn(opts: {
  config: AdmetosConfig;
  discovery: Discovery;
  returnTo: string | null;
}): Promise<{ url: string; flowCookie: string }> {
  const flow: FlowState = {
    state: randomToken(),
    nonce: randomToken(),
    verifier: randomToken(),
    returnTo: safeReturnTo(opts.returnTo),
  };
  const flowCookie = await sealFlow(flow, opts.config.clientSecret, FLOW_TTL_SECONDS);
  const url = new URL(opts.discovery.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: opts.config.clientId,
    redirect_uri: opts.config.redirectUri,
    scope: ADMETOS_SCOPES.join(" "),
    state: flow.state,
    nonce: flow.nonce,
    code_challenge: await pkceChallenge(flow.verifier),
    code_challenge_method: "S256",
    resource: opts.config.audience,
  }).toString();
  return { url: url.toString(), flowCookie };
}

// ----------------------------------------------------------------- complete

/** RFC 6749 2.3.1: form-encode each half before base64. */
export function basicAuth(config: AdmetosConfig): string {
  const id = encodeURIComponent(config.clientId);
  const secret = encodeURIComponent(config.clientSecret);
  return `Basic ${btoa(`${id}:${secret}`)}`;
}

async function exchangeCode(
  config: AdmetosConfig,
  discovery: Discovery,
  code: string,
  verifier: string,
  fetchImpl: FetchLike,
): Promise<{ id_token: string; access_token: string }> {
  let body: Record<string, unknown>;
  try {
    const res = await fetchImpl(discovery.token_endpoint, {
      method: "POST",
      headers: {
        "content-type": "application/x-www-form-urlencoded",
        accept: "application/json",
        authorization: basicAuth(config),
        traceparent: traceparent(),
      },
      body: new URLSearchParams({
        grant_type: "authorization_code",
        code,
        redirect_uri: config.redirectUri,
        code_verifier: verifier,
        resource: config.audience,
      }).toString(),
      cache: "no-store",
      signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
    });
    if (!res.ok) throw new AdmetosError("token_exchange_failed");
    body = (await res.json()) as Record<string, unknown>;
  } catch (e) {
    if (e instanceof AdmetosError) throw e;
    throw new AdmetosError("token_exchange_failed");
  }
  if (typeof body.id_token !== "string") throw new AdmetosError("no_id_token");
  // The access token is authoritative for the org; no token, no sign-in.
  if (typeof body.access_token !== "string") throw new AdmetosError("no_access_token");
  return { id_token: body.id_token, access_token: body.access_token };
}

/** Reason codes the sign-in page may show differently; the rest are generic. */
export const ACCOUNT_LINKED_ELSEWHERE = "account_linked_elsewhere";

async function startBackendSession(
  config: AdmetosConfig,
  tokens: { id_token: string; access_token: string },
  nonce: string,
  fetchImpl: FetchLike,
): Promise<{ sessionToken: string; expiresAt: Date }> {
  if (!config.apiBase) throw new AdmetosError("backend_not_configured");
  let res: Response;
  try {
    res = await fetchImpl(`${config.apiBase}/api/v1/auth/admetos/session`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        authorization: basicAuth(config),
        traceparent: traceparent(),
      },
      body: JSON.stringify({ ...tokens, nonce }),
      cache: "no-store",
      signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
    });
  } catch {
    throw new AdmetosError("backend_unreachable");
  }
  const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) {
    throw new AdmetosError(
      body.detail === ACCOUNT_LINKED_ELSEWHERE ? ACCOUNT_LINKED_ELSEWHERE : "backend_refused",
    );
  }
  const expiresAt = new Date(String(body.expires_at));
  if (typeof body.session_token !== "string" || Number.isNaN(expiresAt.getTime())) {
    throw new AdmetosError("backend_invalid");
  }
  return { sessionToken: body.session_token, expiresAt };
}

export type CompleteResult =
  | { ok: true; returnTo: string; sessionToken: string; expiresAt: Date }
  | { ok: false; reason: string };

export async function completeSignIn(opts: {
  config: AdmetosConfig;
  query: URLSearchParams;
  flowCookie: string | undefined;
  fetchImpl?: FetchLike;
}): Promise<CompleteResult> {
  const fetchImpl = opts.fetchImpl ?? fetch;
  try {
    const flow = await openFlow(opts.flowCookie, opts.config.clientSecret);
    if (!flow) throw new AdmetosError("flow_invalid");
    const state = opts.query.get("state");
    if (!state || !constantTimeEqual(state, flow.state)) {
      throw new AdmetosError("state_mismatch");
    }
    if (opts.query.get("error")) throw new AdmetosError("provider_error");
    const code = opts.query.get("code");
    if (!code) throw new AdmetosError("code_missing");

    const discovery = await discover(opts.config.issuer, fetchImpl);
    const tokens = await exchangeCode(opts.config, discovery, code, flow.verifier, fetchImpl);
    const session = await startBackendSession(opts.config, tokens, flow.nonce, fetchImpl);
    return { ok: true, returnTo: flow.returnTo, ...session };
  } catch (e) {
    if (e instanceof AdmetosError) return { ok: false, reason: e.reason };
    throw e;
  }
}

// ----------------------------------------------------------------- sign-out

/** End the backend session so a copied cookie stops working. Best effort. */
export async function endBackendSession(
  config: AdmetosConfig,
  sessionToken: string,
  fetchImpl: FetchLike = fetch,
): Promise<void> {
  if (!config.apiBase) return;
  try {
    await fetchImpl(`${config.apiBase}/api/v1/auth/admetos/session/end`, {
      method: "POST",
      headers: { authorization: `Bearer ${sessionToken}`, traceparent: traceparent() },
      cache: "no-store",
      signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
    });
  } catch {
    // The cookie is cleared regardless; the session expires on its own.
  }
}

/** Where sign-out continues: the issuer's end-session endpoint, else home. */
export function endSessionUrl(config: AdmetosConfig, discovery: Discovery | null): string {
  if (!discovery?.end_session_endpoint) return config.postLogoutRedirectUri;
  const url = new URL(discovery.end_session_endpoint);
  url.searchParams.set("client_id", config.clientId);
  url.searchParams.set("post_logout_redirect_uri", config.postLogoutRedirectUri);
  return url.toString();
}

// ----------------------------------------------------------------- back-channel

/**
 * OIDC Back-Channel Logout 1.0: the issuer POSTs `logout_token` here; the
 * backend verifies it (logout+jwt, events, no nonce, five minutes, jti
 * replay) and revokes by sid or every session of sub. 200 or 400, nothing else
 * leaks.
 */
export async function forwardBackchannelLogout(
  config: AdmetosConfig,
  logoutToken: string | null,
  fetchImpl: FetchLike = fetch,
): Promise<200 | 400 | 503> {
  if (!logoutToken) return 400;
  if (!config.apiBase) return 503;
  try {
    const res = await fetchImpl(`${config.apiBase}/api/v1/auth/admetos/backchannel-logout`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        authorization: basicAuth(config),
        traceparent: traceparent(),
      },
      body: JSON.stringify({ logout_token: logoutToken }),
      cache: "no-store",
      signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
    });
    if (res.ok) return 200;
    // A refusal is the token's fault; anything else is ours and worth a retry.
    return res.status === 400 || res.status === 422 ? 400 : 503;
  } catch {
    return 503;
  }
}
