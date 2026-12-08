import { NextResponse, type NextRequest } from "next/server";

import { admetosConfig, SESSION_COOKIE } from "@/lib/admetos/config";
import { cookieOptions } from "@/lib/admetos/cookies";
import { discover, endBackendSession, endSessionUrl } from "@/lib/admetos/flow";

/**
 * Sign out (POST, from a form, so a cross-site link cannot sign anyone out):
 * end the backend session, clear the cookie, continue to the issuer's
 * end-session endpoint.
 */
export async function POST(request: NextRequest) {
  const config = admetosConfig();
  if (!config) return new NextResponse(null, { status: 404 });
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (token) await endBackendSession(config, token);
  const discovery = await discover(config.issuer).catch(() => null);
  const res = NextResponse.redirect(endSessionUrl(config, discovery), { status: 303 });
  res.cookies.set(SESSION_COOKIE, "", cookieOptions(0));
  res.headers.set("Cache-Control", "no-store");
  return res;
}
