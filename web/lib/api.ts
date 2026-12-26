// Thin client around the Modal FastAPI backend. Each call attaches the
// caller's backend bearer (a Clerk session JWT, or the Admetos session when
// Sign in with Admetos is on); the backend verifies it.

import { backendOrigin } from "@/lib/backend-origin";
import { redirect } from "next/navigation";

import { isAdmetosEnabled } from "@/lib/admetos/config";
import { backendToken } from "@/lib/identity-server";

const BASE = backendOrigin();

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = await backendToken();
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(init.headers ?? {}),
    },
    cache: "no-store",
  });
  // An Admetos session ended elsewhere (sign-out, back-channel logout) still
  // has its cookie; send the person to sign in rather than to an error page.
  if (res.status === 401 && isAdmetosEnabled()) redirect("/sign-in");
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.json() as Promise<T>;
}
