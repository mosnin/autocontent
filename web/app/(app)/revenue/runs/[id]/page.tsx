// One attribution run and the evidence behind every conclusion in it: for
// each deal, the chain from the deal through identity, consent and the
// touches to the credit, or the single reason it was not credited. The
// stored run is reconciled against the ledgers on every view.

import { notFound } from "next/navigation";

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { Cell, DataTable, Row, ToneBadge, when } from "@/components/revenue/kit";
import { api } from "@/lib/api";
import {
  CHANNEL_LABEL,
  formatByCurrency,
  formatMinor,
  reasonLabel,
  shortRef,
  type EvidenceStep,
  type OutcomeEvidence,
  type RunDetail,
} from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

const STEP_LABEL: Record<EvidenceStep["kind"], string> = {
  outcome: "Deal",
  identity: "Person",
  consent: "Consent",
  touch: "Touch",
  credit: "Credit",
};

/** Touch steps name the campaign the reader knows, not its URN. */
function stepDetail(s: EvidenceStep, names: Record<string, string>): string {
  if (s.kind !== "touch") return s.detail;
  const urn = s.detail.split(" touch on ")[1];
  const name = urn ? names[urn] : undefined;
  return name ? `${CHANNEL_LABEL[s.detail.split(" ")[0]] ?? "Campaign"} touch on ${name}` : s.detail;
}

function Chain({ ev, names }: { ev: OutcomeEvidence; names: Record<string, string> }) {
  return (
    <ol className="mt-3 space-y-2 border-l pl-4">
      {ev.chain.map((s, i) => (
        <li key={`${s.kind}-${i}`} className="relative text-xs">
          <span aria-hidden className="absolute -left-[1.3rem] top-1 size-2 rounded-full border bg-background" />
          <span className="font-medium text-foreground">{STEP_LABEL[s.kind]}</span>{" "}
          {s.kind === "credit" && names[s.ref] ? (
            <span className="text-muted-foreground">{names[s.ref]}</span>
          ) : null}
          <div className="text-muted-foreground">{stepDetail(s, names)}</div>
          <div className="font-mono text-[11px] text-muted-foreground/80 break-all">
            {s.ref}
            {s.at ? `  ${when(s.at)}` : ""}
          </div>
        </li>
      ))}
    </ol>
  );
}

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
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {run.reconciliation.ok ? (
            <ToneBadge tone="good">Reconciled with the ledgers</ToneBadge>
          ) : (
            <ToneBadge tone="bad">{run.reconciliation.issues.length} reconciliation issues</ToneBadge>
          )}
          <span className="font-mono">{run.version}</span>
          <span className="font-mono">input {run.input_sha256.slice(0, 12)}</span>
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
                <Cell className="max-w-[9rem] sm:max-w-[16rem]">
                  <div className="truncate font-medium">{names[r.campaign_urn] || shortRef(r.campaign_urn)}</div>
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
        actions={other > 0 ? <span className="text-xs text-muted-foreground">
              {other} open or lost {other === 1 ? "deal" : "deals"} not shown
            </span> : undefined}
      >
        {won.length === 0 ? (
          <p className="text-sm text-muted-foreground">No won deals were on record at this time.</p>
        ) : (
          <div className="grid gap-3 lg:grid-cols-2">
            {won.map((o) => (
              <article key={o.outcome_id} className="rounded-lg border bg-card p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-mono text-sm font-medium tabular-nums">
                      {formatMinor(o.value_minor, o.currency)}
                    </div>
                    <div className="truncate font-mono text-[11px] text-muted-foreground">{o.source_ref}</div>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <ToneBadge tone={o.evidence_level === "signed_source" ? "good" : "quiet"}>
                      {o.evidence_level === "signed_source" ? "Signed" : "API"}
                    </ToneBadge>
                    {o.attributed ? (
                      <ToneBadge tone="good">
                        {names[o.campaign_urn ?? ""] || "Credited"}
                      </ToneBadge>
                    ) : (
                      <ToneBadge tone="wait">{reasonLabel(o.reason)}</ToneBadge>
                    )}
                  </div>
                </div>
                <Chain ev={o} names={names} />
              </article>
            ))}
          </div>
        )}
        <ul className="mt-4 space-y-1 text-xs text-muted-foreground">
          {run.result.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      </DashPanel>
    </div>
  );
}

