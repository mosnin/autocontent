// One attribution run and the evidence behind every conclusion in it: for
// each deal, the chain from the deal through identity, consent and the
// touches to the credit, or the single reason it was not credited. The
// stored run is reconciled against the ledgers on every view.

import { notFound } from "next/navigation";

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { DealCard, creditRule } from "@/components/revenue/deal-evidence";
import { Cell, DataTable, RecordLink, Row, ToneBadge, when } from "@/components/revenue/kit";
import { api } from "@/lib/api";
import {
  CHANNEL_LABEL,
  formatByCurrency,
  formatMinor,
  type RunDetail,
} from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

export default async function RevenueRunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  let run: RunDetail;
  try {
    run = await api<RunDetail>(`/api/v1/revenue/runs/${encodeURIComponent(id)}`);
  } catch {
    notFound();
  }
  const names = run.campaign_names;
  const won = run.result.outcomes.filter((o) => o.state === "won");
  const other = run.result.outcomes.length - won.length;

  return (
    <div className="space-y-10">
      <DashHeading
        as="h1"
        sub={`${run.totals.attributed ?? 0} of ${run.totals.won ?? 0} won deals credited, ${formatByCurrency(run.revenue, "attributed_minor")} of ${formatByCurrency(run.revenue, "won_minor")}.`}
      >
        Run of {when(run.as_of)}
      </DashHeading>

      <DashPanel delay={0.04}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
          {run.reconciliation.ok ? (
            <ToneBadge tone="good">Matches the ledgers</ToneBadge>
          ) : (
            <ToneBadge tone="bad">
              {run.reconciliation.issues.length} {run.reconciliation.issues.length === 1 ? "mismatch" : "mismatches"} with the ledgers
            </ToneBadge>
          )}
          <span title={`${run.version}, input ${run.input_sha256}`}>{creditRule(run)}</span>
        </div>
        {!run.reconciliation.ok ? (
          <ul className="mt-3 space-y-1 text-xs text-destructive">
            {run.reconciliation.issues.map((i) => (
              <li key={`${i.code}:${i.entity_id}`}>{i.message}</li>
            ))}
          </ul>
        ) : null}
      </DashPanel>

      {run.result.rows.length > 0 ? (
        <DashPanel delay={0.08} title="Credited campaigns">
          <DataTable
            columns={[
              { label: "Campaign" },
              { label: "Product", wide: true },
              { label: "Revenue", align: "right" },
              { label: "Deals", align: "right" },
            ]}
          >
            {run.result.rows.map((r) => (
              <Row key={`${r.campaign_urn}:${r.currency}`}>
                <Cell className="min-w-[9rem] max-w-[16rem] whitespace-normal">
                  <RecordLink urn={r.campaign_urn} className="block break-words font-medium">
                    {names[r.campaign_urn] || "Untitled campaign"}
                  </RecordLink>
                </Cell>
                <Cell wide>
                  <ToneBadge tone="quiet">{CHANNEL_LABEL[r.channel] ?? r.channel}</ToneBadge>
                </Cell>
                <Cell align="right" mono>{formatMinor(r.revenue_minor, r.currency)}</Cell>
                <Cell align="right" mono>{r.won_outcomes}</Cell>
              </Row>
            ))}
          </DataTable>
        </DashPanel>
      ) : null}

      <DashPanel
        delay={0.12}
        title="Evidence by deal"
        actions={
          other > 0 ? (
            <span className="text-xs text-muted-foreground">
              {other} open or lost {other === 1 ? "deal" : "deals"} not shown
            </span>
          ) : undefined
        }
      >
        {won.length === 0 ? (
          <p className="text-sm text-muted-foreground">No deal had been won by this date.</p>
        ) : (
          <div className="grid gap-3 lg:grid-cols-2">
            {won.map((o) => (
              <DealCard key={o.outcome_id} o={o} run={run} />
            ))}
          </div>
        )}
        {run.result.limitations.length > 0 ? (
          <div className="mt-6 max-w-2xl">
            <h3 className="text-xs font-medium text-foreground">Limits of this run</h3>
            <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-xs text-muted-foreground">
              {run.result.limitations.map((l) => (
                <li key={l}>{l}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </DashPanel>
    </div>
  );
}
