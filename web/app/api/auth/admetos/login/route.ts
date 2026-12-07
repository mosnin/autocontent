import { NextResponse, type NextRequest } from "next/server";

import { admetosConfig, FLOW_COOKIE, FLOW_COOKIE_PATH, FLOW_TTL_SECONDS } from "@/lib/admetos/config";
import { cookieOptions, logAdmetos } from "@/lib/admetos/cookies";
import { AdmetosError, discover, startSignIn } from "@/lib/admetos/flow";

/** Start Sign in with Admetos: seal state/nonce/PKCE, redirect to the issuer. */
export async function GET(request: NextRequest) {
  const config = admetosConfig();
  if (!config) return new NextResponse(null, { status: 404 });
  const { origin, searchParams } = request.nextUrl;
  try {
    const discovery = await discover(config.issuer);
    const { url, flowCookie } = await startSignIn({
      config,
      discovery,
      returnTo: searchParams.get("redirect_url"),
    });
    const res = NextResponse.redirect(url, { status: 303 });
    res.cookies.set(FLOW_COOKIE, flowCookie, cookieOptions(FLOW_TTL_SECONDS, FLOW_COOKIE_PATH));
    res.headers.set("Cache-Control", "no-store");
    return res;
  } catch (e) {
    logAdmetos("login unavailable", e instanceof AdmetosError ? e.reason : "unexpected");
    return NextResponse.redirect(`${origin}/sign-in?error=admetos`, { status: 303 });
  }
}
