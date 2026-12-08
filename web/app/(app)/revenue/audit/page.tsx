// The append-only Revenue audit log: policy changes (with before and after),
// consents, reported deals, runs and conversion decisions.

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { Cell, DataTable, EmptyCard, Row, TextLink, ToneBadge, when } from "@/components/revenue/kit";
import { api } from "@/lib/api";
import type { AuditRow } from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

const ACTION: Record<string, [string, "good" | "wait" | "bad" | "quiet"]> = {
  "policy.changed": ["Policy changed", "wait"],
  "consent.granted": ["Consent granted", "good"],
  "consent.denied": ["Consent denied", "quiet"],
  "consent.revoked": ["Consent revoked", "bad"],
  "outcome.reported": ["Deal reported", "quiet"],
  "run.created": ["Attribution run", "good"],
  "conversion.blocked": ["Conversion blocked", "bad"],
  "conversion.preview": ["Conversion awaiting you", "wait"],
  "conversion.approved": ["Conversion approved", "good"],
  "conversion.approval_refused": ["Approval refused", "bad"],
};

const ACTOR: Record<string, string> = { scalar: "Scalar", system: "Marketer" };

const TARGET: Record<string, string> = { outcome: "Deal", consent: "Consent", touch: "Touch" };

export default async function RevenueAuditPage() {
  const rows = await api<AuditRow[]>("/api/v1/revenue/audit");
  return (
    <div className="space-y-8">
      <DashHeading as="h1" sub="Append-only. Every policy change, consent, deal, run and decision.">
        Audit log
      </DashHeading>
      <DashPanel delay={0.05}>
        {rows.length === 0 ? (
          <EmptyCard title="Nothing recorded yet">
            <p>Changes to Revenue are written here as they happen.</p>
          </EmptyCard>
        ) : (
          <DataTable columns={[{ label: "Event" }, { label: "By", wide: true }, { label: "Record" }, { label: "When" }]}>
            {rows.map((a) => {
              const [label, tone] = ACTION[a.action] ?? [a.action, "quiet" as const];
              return (
                <Row key={a.id}>
                  <Cell className="whitespace-nowrap">
                    <ToneBadge tone={tone}>{label}</ToneBadge>
                  </Cell>
                  <Cell wide className="whitespace-nowrap text-muted-foreground">
                    {a.actor_email || ACTOR[a.actor] || a.actor}
                  </Cell>
                  <Cell className="text-xs">
                    {a.target_type === "run" ? (
                      <TextLink href={`/revenue/runs/${a.target_id}`}>Run</TextLink>
                    ) : a.target_type === "policy" ? (
                      <TextLink href="/revenue/policy">Policy</TextLink>
                    ) : a.target_type === "conversion" ? (
                      <TextLink href="/revenue/conversions">Conversion</TextLink>
                    ) : (
                      <span className="text-muted-foreground" title={a.target_id}>
                        {TARGET[a.target_type] ?? "Record"}
                      </span>
                    )}
                  </Cell>
                  <Cell className="whitespace-nowrap text-muted-foreground">{when(a.created_at)}</Cell>
                </Row>
              );
            })}
          </DataTable>
        )}
      </DashPanel>
    </div>
  );
}
