import { api } from "@/lib/api";
import type { User } from "@/lib/types";
import { PrivacyClient } from "./PrivacyClient";

export const dynamic = "force-dynamic";

// Data & privacy: GDPR data portability (export) and right to erasure
// (account deletion). The heavy lifting is client-side in PrivacyClient;
// here we only resolve the user's email for the delete confirmation.
export default async function PrivacyPage() {
  // Best-effort: if the lookup fails the delete dialog falls back to
  // requiring the word DELETE instead of the exact email.
  let email: string | null = null;
  try {
    const user = await api<User>("/api/v1/users/me");
    email = user.email;
  } catch {
    // ignore - client handles the null case
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">
        Data &amp; privacy
      </h1>

      <PrivacyClient email={email} />
    </div>
  );
}
