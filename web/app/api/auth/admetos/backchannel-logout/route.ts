import { NextResponse, type NextRequest } from "next/server";

import { admetosConfig } from "@/lib/admetos/config";
import { logAdmetos } from "@/lib/admetos/cookies";
import { fetchInTrace, forwardBackchannelLogout, traceIdOf, traceparent } from "@/lib/admetos/flow";

/**
 * OIDC Back-Channel Logout 1.0 (the manifest's backchannelLogoutUri). The
 * issuer POSTs a form-encoded `logout_token`; the backend verifies it and
 * revokes the matching sessions.
 */
export async function POST(request: NextRequest) {
  const config = admetosConfig();
  if (!config) return new NextResponse(null, { status: 404 });
  let logoutToken: string | null = null;
  try {
    const form = await request.formData();
    const value = form.get("logout_token");
    logoutToken = typeof value === "string" ? value : null;
  } catch {
    logoutToken = null;
  }
  // This hop continues the issuer's trace; the backend call is a span under it.
  const trace = traceparent(request.headers.get("traceparent"));
  const status = await forwardBackchannelLogout(config, logoutToken, fetchInTrace(trace));
  if (status !== 200) logAdmetos("back-channel logout", `${status} trace=${traceIdOf(trace)}`);
  return new NextResponse(null, { status, headers: { "Cache-Control": "no-store" } });
}
