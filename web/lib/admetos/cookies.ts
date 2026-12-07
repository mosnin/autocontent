/** Cookie attributes for the Admetos session and flow cookies. */
export function cookieOptions(maxAgeSeconds: number, path = "/") {
  return {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax" as const,
    path,
    maxAge: maxAgeSeconds,
  };
}

/** Refusals are logged with a reason code, never with token contents. */
export function logAdmetos(event: string, reason: string): void {
  console.warn(`[admetos] ${event}: ${reason}`);
}
