import { api } from "@/lib/api";
import type { PersonalAccessToken } from "@/lib/types";
import { TokensClient } from "./TokensClient";

export const dynamic = "force-dynamic";

export default async function TokensPage() {
  const tokens = await api<PersonalAccessToken[]>("/api/v1/tokens");

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">
          Personal access tokens
        </h1>
        <p className="text-sm text-muted-foreground">
          A token can do anything your account can. Treat it like a password.
        </p>
      </div>

      <TokensClient tokens={tokens} />
    </div>
  );
}
