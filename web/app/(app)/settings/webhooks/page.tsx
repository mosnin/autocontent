import { api } from "@/lib/api";
import type { WebhookEndpoint } from "@/lib/webhooks-client";
import { WebhooksClient } from "./WebhooksClient";

export const dynamic = "force-dynamic";

export default async function WebhooksPage() {
  // Fetched server-side and handed to the client as SWR fallbackData so the
  // list renders immediately, then revalidates in the browser.
  const endpoints = await api<WebhookEndpoint[]>("/api/v1/webhook-endpoints");

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Webhooks</h1>
        <p className="text-sm text-muted-foreground">
          Every delivery is signed with a per-endpoint secret.
        </p>
      </div>

      <WebhooksClient initial={endpoints} />
    </div>
  );
}
