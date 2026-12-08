import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse, type NextFetchEvent, type NextRequest } from "next/server";

import { isAdmetosEnabled, SESSION_COOKIE } from "@/lib/admetos/config";

// Every first-level segment under `app/(app)/`. This list is the auth
// boundary for the whole product, and it is checked against the actual
// directory listing by `tests/test_web_route_protection.py` - a new page
// added under (app)/ without a matching entry here fails CI rather than
// shipping unprotected. It has silently drifted before (library,
// templates, and campaigns were all live and unauthenticated), which is
// why the invariant is enforced by a test instead of by remembering.
const APP_SEGMENTS = [
  "ad-creatives",
  "admin",
  "ads",
  "articles",
  "calendar",
  "campaigns",
  "connect",
  "dashboard",
  "dramas",
  "home",
  "library",
  "motion",
  "niches",
  "onboarding",
  "queue",
  "revenue",
  "scheduled",
  "seo-audit",
  "settings",
  "templates",
  "ugc",
] as const;

const APP_GROUP = `/(${APP_SEGMENTS.join("|")})(.*)`;

const isProtected = createRouteMatcher([APP_GROUP]);

// Must be a real app path. When signInUrl is unset, Clerk's protect()
// rewrites the request to Next's /_not-found (x-clerk-auth-reason:
// protect-rewrite). That is the logged-out /dashboard 404 — the route
// exists, the session does not, and the user never reaches /sign-in.
const SIGN_IN_URL = "/sign-in";
const SIGN_UP_URL = "/sign-up";

const clerk = clerkMiddleware(
  async (auth, req) => {
    if (isProtected(req)) {
      await auth.protect({
        unauthenticatedUrl: new URL(SIGN_IN_URL, req.url).toString(),
      });
    }
  },
  { signInUrl: SIGN_IN_URL, signUpUrl: SIGN_UP_URL },
);

// Sign in with Admetos (when ADMETOS_* are set) replaces Clerk entirely: Clerk
// never runs, so it needs no keys. The cookie only gates navigation; the
// backend checks the session on every call and refuses Clerk tokens.
function admetos(req: NextRequest) {
  if (isProtected(req) && !req.cookies.get(SESSION_COOKIE)?.value) {
    const url = new URL(SIGN_IN_URL, req.url);
    url.searchParams.set("redirect_url", `${req.nextUrl.pathname}${req.nextUrl.search}`);
    return NextResponse.redirect(url);
  }
  return NextResponse.next();
}

export default function middleware(req: NextRequest, event: NextFetchEvent) {
  return isAdmetosEnabled() ? admetos(req) : clerk(req, event);
}

export const config = {
  // Auth middleware runs ONLY where auth exists: the app, the auth pages,
  // and the JWT-attaching proxy. Marketing pages never touch Clerk - no
  // handshake redirects, no auth latency, no clerk-js in their bundles.
  // That exemption is why this stays an allow-list rather than being
  // inverted to "everything except marketing".
  matcher: [
    // This MUST be a literal. Next statically analyses `config` at build
    // time and refuses anything it cannot fold to a constant - building it
    // from APP_SEGMENTS above fails the build with "Unknown identifier
    // APP_GROUP". So it is duplicated here and kept honest by
    // test_web_route_protection.py, which recomputes it from APP_SEGMENTS
    // and diffs the two.
    "/(ad-creatives|admin|ads|articles|calendar|campaigns|connect|dashboard|dramas|home|library|motion|niches|onboarding|queue|revenue|scheduled|seo-audit|settings|templates|ugc)(.*)",
    "/(sign-in|sign-up)(.*)",
    "/api/proxy(.*)",
    // Media manager: GET stays public, POST/DELETE check the admin role
    // in-route - clerkMiddleware just needs to run here so auth() is
    // available (under Admetos the route asks the backend instead).
    "/api/media",
  ],
};
