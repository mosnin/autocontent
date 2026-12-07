// Attribution runs: every stored run, newest first. A run is reproducible
// (its input fingerprint names the ledgers and policy it read), so the list
// is also the history of what Revenue has concluded and when.

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { RunAttributionButton } from "@/components/revenue/actions";
import { Cell, DataTable, EmptyCard, Row, TextLink, when } from "@/components/revenue/kit";
import { api } from "@/lib/api";
import { formatByCurrency, type RunSummary } from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

const MODEL: Record<string, string> = {
  last_eligible_touch: "Last touch",
  first_eligible_touch: "First touch",
};

export default async function RevenueRunsPage() {
  const runs = await api<RunSummary[]>("/api/v1/revenue/runs");
  return (
    <div className="space-y-8">
      <DashHeading as="h1" sub="Each run reads your ledgers and policy at one moment and keeps the result.">
        Attribution runs
      </DashHeading>
      <DashPanel delay={0.05} title={runs.length ? `${runs.length} ${runs.length === 1 ? "run" : "runs"}` : undefined} actions={runs.length ? <RunAttributionButton /> : undefined}>
        {runs.length === 0 ? (
          <EmptyCard title="No runs yet" action={<RunAttributionButton />}>
            <p>A run credits each won deal to a consented campaign touch, or says why it cannot.</p>
          </EmptyCard>
        ) : (
          <DataTable
            columns={[
              { label: "As of" },
              { label: "Credit", wide: true },
              { label: "Won deals", align: "right", wide: true },
              { label: "Attributed", align: "right" },
              { label: "Revenue", align: "right" },
            ]}
          >
            {runs.map((r) => (
              <Row key={r.id}>
                <Cell>
                  <TextLink href={`/revenue/runs/${r.id}`}>{when(r.as_of)}</TextLink>
                  <div className="font-mono text-[11px] text-muted-foreground">{r.input_sha256.slice(0, 10)}</div>
                </Cell>
                <Cell wide className="text-muted-foreground">
                  {MODEL[r.model] ?? r.model}, {r.window_days} days
                </Cell>
                <Cell align="right" mono wide>{r.totals.won ?? 0}</Cell>
                <Cell align="right" mono>{r.totals.attributed ?? 0}</Cell>
                <Cell align="right" mono>{formatByCurrency(r.revenue, "attributed_minor")}</Cell>
              </Row>
            ))}
          </DataTable>
        )}
      </DashPanel>
    </div>
  );
}
