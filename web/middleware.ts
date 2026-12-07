import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse, type NextFetchEvent, type NextRequest } from "next/server";

import { isAdmetosEnabled, SESSION_COOKIE } from "@/lib/admetos/config";

const isProtected = createRouteMatcher([
  "/home(.*)",
  "/onboarding(.*)",
  "/dashboard(.*)",
  "/queue(.*)",
  "/calendar(.*)",
  "/articles(.*)",
  "/ads(.*)",
  "/connect(.*)",
  "/settings(.*)",
  "/niches(.*)",
  "/admin(.*)",
]);

const clerk = clerkMiddleware(async (auth, req) => {
  if (isProtected(req)) await auth.protect();
});

// Sign in with Admetos (when ADMETOS_* are set) replaces Clerk entirely: Clerk
// never runs, so it needs no keys. The cookie only gates navigation; the
// backend checks the session on every call and refuses Clerk tokens.
function admetos(req: NextRequest) {
  if (isProtected(req) && !req.cookies.get(SESSION_COOKIE)?.value) {
    const url = new URL("/sign-in", req.url);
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
  // and the JWT-attaching proxy. Marketing pages never touch Clerk — no
  // handshake redirects, no auth latency, no clerk-js in their bundles.
  matcher: [
    "/(home|onboarding|dashboard|queue|calendar|articles|ads|connect|settings|niches|admin)(.*)",
    "/(sign-in|sign-up)(.*)",
    "/api/proxy(.*)",
    // Media manager: GET stays public, POST/DELETE check auth() in-route —
    // clerkMiddleware just needs to run here so auth() is available.
    "/api/media",
  ],
};
