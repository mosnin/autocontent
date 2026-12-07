import { api } from "@/lib/api";
import { signedInUserId } from "@/lib/identity-server";

/**
 * Server-only admin gate. A signed-in user id (Clerk, or Admetos when
 * ADMETOS_* is set; see lib/identity-server.ts) only proves a session exists;
 * the product's admin role lives in the API DB and is never trusted from
 * a token claim. Fail closed if the role cannot be confirmed.
 */
export type AdminGate =
  | { ok: true; userId: string }
  | { ok: false; status: 401 | 403 };

export async function requireAdmin(): Promise<AdminGate> {
  const userId = await signedInUserId();
  if (!userId) return { ok: false, status: 401 };

  try {
    const me = await api<{ role?: string }>("/api/v1/users/me");
    if (me.role !== "admin") return { ok: false, status: 403 };
    return { ok: true, userId };
  } catch {
    return { ok: false, status: 403 };
  }
}
