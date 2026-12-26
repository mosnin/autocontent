// Who is calling, for server code (route handlers, server components). One
// answer whichever identity provider is on: Clerk by default, or Sign in with
// Admetos when ADMETOS_* are set (lib/admetos/config.ts). Nothing else in the
// server tree should ask Clerk directly.
import "server-only";

import { auth } from "@clerk/nextjs/server";
import { backendOrigin } from "@/lib/backend-origin";
import { cookies } from "next/headers";

import { isAdmetosEnabled, SESSION_COOKIE } from "@/lib/admetos/config";

/** The bearer the FastAPI backend accepts for the current request, or null. */
export async function backendToken(): Promise<string | null> {
  if (isAdmetosEnabled()) {
    return (await cookies()).get(SESSION_COOKIE)?.value ?? null;
  }
  const { getToken } = await auth();
  return await getToken();
}

/**
 * The signed-in user's id, or null. Under Admetos the cookie is only a
 * handle, so the backend is asked whether it is still a live session.
 */
export async function signedInUserId(): Promise<string | null> {
  if (!isAdmetosEnabled()) {
    try {
      return (await auth()).userId;
    } catch {
      return null;
    }
  }
  const token = await backendToken();
  const base = backendOrigin();
  if (!token || !base) return null;
  try {
    const res = await fetch(`${base}/api/v1/users/me`, {
      headers: { authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (!res.ok) return null;
    const me = (await res.json()) as { id?: unknown };
    return typeof me.id === "string" ? me.id : null;
  } catch {
    return null;
  }
}
