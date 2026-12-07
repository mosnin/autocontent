import { NextResponse, type NextRequest } from "next/server";

import {
  admetosConfig,
  FLOW_COOKIE,
  FLOW_COOKIE_PATH,
  SESSION_COOKIE,
} from "@/lib/admetos/config";
import { cookieOptions, logAdmetos } from "@/lib/admetos/cookies";
import { ACCOUNT_LINKED_ELSEWHERE, completeSignIn, fetchInTrace, traceIdOf, traceparent } from "@/lib/admetos/flow";

/** Finish Sign in with Admetos and set the session cookie. */
export async function GET(request: NextRequest) {
  const config = admetosConfig();
  if (!config) return new NextResponse(null, { status: 404 });
  const { origin, searchParams } = request.nextUrl;

  // The code exchange and the backend session continue the caller's trace.
  const trace = traceparent(request.headers.get("traceparent"));
  let result;
  try {
    result = await completeSignIn({
      config,
      query: searchParams,
      flowCookie: request.cookies.get(FLOW_COOKIE)?.value,
      fetchImpl: fetchInTrace(trace),
    });
  } catch {
    result = { ok: false as const, reason: "unexpected" };
  }

  const res = result.ok
    ? NextResponse.redirect(`${origin}${result.returnTo}`, { status: 303 })
    : NextResponse.redirect(
        `${origin}/sign-in?error=${result.reason === ACCOUNT_LINKED_ELSEWHERE ? "linked" : "admetos"}`,
        { status: 303 },
      );
  if (result.ok) {
    const maxAge = Math.max(0, Math.floor((result.expiresAt.getTime() - Date.now()) / 1000));
    res.cookies.set(SESSION_COOKIE, result.sessionToken, cookieOptions(maxAge));
  } else {
    logAdmetos("sign-in refused", `${result.reason} trace=${traceIdOf(trace)}`);
  }
  // Single use, whatever happened.
  res.cookies.set(FLOW_COOKIE, "", cookieOptions(0, FLOW_COOKIE_PATH));
  res.headers.set("Cache-Control", "no-store");
  return res;
}
