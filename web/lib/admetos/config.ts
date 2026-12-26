/**
 * "Sign in with Admetos" configuration.
 *
 * On only when ADMETOS_ISSUER, ADMETOS_CLIENT_ID and ADMETOS_CLIENT_SECRET are
 * all set. On means Admetos is the ONLY human sign-in: Clerk's pages are not
 * offered, the middleware does not run Clerk, and the backend (given the same
 * three variables) refuses Clerk tokens. Off means nothing changes.
 *
 * Pure: reads an env source (process.env by default) and imports nothing
 * Node-only, so the middleware, route handlers, server components and tests
 * share one answer.
 */

import { backendOrigin, verifyDeploymentIdentity } from "../backend-origin";

/** This app's id in its manifest (public/.well-known/admetos-app.json). */
export const ADMETOS_APP_ID = "marketer";

/** `email` puts `email` + `email_verified` in the ID token (account linking). */
export const ADMETOS_SCOPES = ["openid", "profile", "email", "org:read"];

export const ADMETOS_ROUTE_BASE = "/api/auth/admetos";
export const ADMETOS_LOGIN_PATH = `${ADMETOS_ROUTE_BASE}/login`;
export const ADMETOS_CALLBACK_PATH = `${ADMETOS_ROUTE_BASE}/callback`;
export const ADMETOS_LOGOUT_PATH = `${ADMETOS_ROUTE_BASE}/logout`;
export const ADMETOS_BACKCHANNEL_PATH = `${ADMETOS_ROUTE_BASE}/backchannel-logout`;

/** The httpOnly cookie holding the backend's opaque session token. */
export const SESSION_COOKIE = "marketer_admetos_session";
/** State, nonce and PKCE verifier for one in-flight sign-in (sealed). */
export const FLOW_COOKIE = "marketer_admetos_flow";
export const FLOW_COOKIE_PATH = ADMETOS_ROUTE_BASE;
export const FLOW_TTL_SECONDS = 600;

export interface AdmetosConfig {
  /** No trailing slash; must equal the discovery document's `issuer`. */
  issuer: string;
  clientId: string;
  clientSecret: string;
  /** RFC 8707 resource: the audience this app's access tokens carry. */
  audience: string;
  redirectUri: string;
  postLogoutRedirectUri: string;
  /** The FastAPI backend that verifies tokens and owns sessions. */
  apiBase: string;
}

type EnvSource = Record<string, string | undefined>;

export function appAudience(appId: string = ADMETOS_APP_ID): string {
  return `urn:admetos:app:${appId}`;
}

/** Canonical public origin; same variable the sitemap uses. */
export function appOrigin(source: EnvSource = process.env): string {
  return (source.NEXT_PUBLIC_SITE_URL || "https://www.marketer.sh").trim().replace(/\/+$/, "");
}

export function admetosConfig(source: EnvSource = process.env): AdmetosConfig | null {
  verifyDeploymentIdentity(source);
  const issuer = source.ADMETOS_ISSUER?.trim().replace(/\/+$/, "");
  const clientId = source.ADMETOS_CLIENT_ID?.trim();
  const clientSecret = source.ADMETOS_CLIENT_SECRET?.trim();
  if (!issuer || !clientId || !clientSecret) return null;
  const origin = appOrigin(source);
  return {
    issuer,
    clientId,
    clientSecret,
    audience: appAudience(),
    redirectUri: `${origin}${ADMETOS_CALLBACK_PATH}`,
    postLogoutRedirectUri: `${origin}/`,
    apiBase: backendOrigin(source),
  };
}

export function isAdmetosEnabled(source: EnvSource = process.env): boolean {
  return admetosConfig(source) !== null;
}
