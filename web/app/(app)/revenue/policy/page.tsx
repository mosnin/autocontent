// Policy and sources: the rules Revenue applies and where deals come from.
// Defaults are fail-closed: conversions off, a person approves each one,
// and only signed sources count as proof. Every change is audited.

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { PolicyForm } from "@/components/revenue/actions";
import { ToneBadge, when } from "@/components/revenue/kit";
import { api } from "@/lib/api";
import type { RevenuePolicy, RevenueSource } from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

const SOURCE_NOTE: Record<string, string> = {
  scalar: "Deal events from Scalar over the Admetos event bus, signed and matched to this account.",
  api: "Deals reported through the API, the CLI or an agent over MCP.",
};

export default async function RevenuePolicyPage() {
  const [policy, sources] = await Promise.all([
    api<RevenuePolicy>("/api/v1/revenue/policy"),
    api<RevenueSource[]>("/api/v1/revenue/sources"),
  ]);
  return (
    <div className="space-y-10">
      <DashHeading as="h1" sub={policy.updated_at ? `Last changed ${when(policy.updated_at)}` : "Defaults are in force."}>
        Policy and sources
      </DashHeading>
      <DashPanel delay={0.05} title="Policy">
        <PolicyForm initial={policy} />
      </DashPanel>
      <DashPanel delay={0.1} title="Sources">
        <div className="divide-y rounded-lg border bg-card">
          {sources.map((s) => (
            <div key={s.name} className="flex flex-wrap items-start justify-between gap-3 p-4">
              <div className="min-w-0 max-w-xl">
                <div className="text-sm font-medium">{s.label}</div>
                <p className="mt-0.5 text-xs text-muted-foreground">{SOURCE_NOTE[s.name] ?? ""}</p>
                {s.name === "scalar" && !s.configured ? (
                  <p className="mt-1 text-xs text-muted-foreground">
                    Set <code className="font-mono">MARKETER_REVENUE_SCALAR_WEBHOOK_SECRETS</code> to
                    the bus subscription secret to accept events.
                  </p>
                ) : null}
              </div>
              <div className="flex gap-1.5">
                <ToneBadge tone={s.evidence_level === "signed_source" ? "good" : "quiet"}>
                  {s.evidence_level === "signed_source" ? "Signed" : "Unsigned"}
                </ToneBadge>
                <ToneBadge tone={s.configured ? "good" : "wait"}>
                  {s.configured ? "Connected" : "Not connected"}
                </ToneBadge>
              </div>
            </div>
          ))}
        </div>
      </DashPanel>
    </div>
  );
}
