// Revenue overview: which campaigns closed revenue, on evidence. Everything
// shown comes from the latest stored attribution run and the caller's own
// ledgers; with nothing recorded the page says so and shows how records
// arrive. It never shows sample data.

import { BadgeCheck, CircleDollarSign, Footprints, Hourglass } from "lucide-react";

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { RunAttributionButton } from "@/components/revenue/actions";
import { Cell, DataTable, EmptyCard, ProofBadge, Row, TextLink, ToneBadge, when } from "@/components/revenue/kit";
import { SquareStatsCards } from "@/components/square/stats-cards";
import { api } from "@/lib/api";
import {
  CHANNEL_LABEL,
  formatByCurrency,
  formatMinor,
  shortRef,
  type RevenueOverview,
} from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

export default async function RevenuePage() {
  const ov = await api<RevenueOverview>("/api/v1/revenue/overview");
  const run = ov.latest_run;
  const hasLedger = ov.counts.touches > 0 || ov.counts.deals > 0;
  const proven = ov.campaigns.filter((c) => c.proof === "proven").length;

  return (
    <div className="space-y-10">
      <DashHeading
        as="h1"
        sub="Closed deals traced back to consented campaign touches. Descriptive, never causal."
      >
        Revenue you can prove
      </DashHeading>

      <DashPanel delay={0.05}>
        <SquareStatsCards
          stats={[
            {
              key: "attributed",
              label: "Attributed revenue",
              icon: CircleDollarSign,
              value: run ? formatByCurrency(run.revenue, "attributed_minor") : formatMinor(0),
              delta: run
                ? { text: `of ${formatByCurrency(run.revenue, "won_minor")} won` }
                : null,
            },
            {
              key: "proven",
              label: "Campaigns proven",
              icon: BadgeCheck,
              value: String(proven),
              delta: run ? { text: `of ${ov.campaigns.length} credited` } : null,
            },
            {
              key: "touches",
              label: "Consented touches",
              icon: Footprints,
              value: ov.counts.touches.toLocaleString("en-US"),
              delta: { text: `${ov.counts.deals.toLocaleString("en-US")} deals` },
            },
            {
              key: "awaiting",
              label: "Awaiting approval",
              icon: Hourglass,
              value: String(ov.counts.awaiting),
              delta: { text: ov.policy.deliveries_enabled ? "Conversions on" : "Conversions off" },
            },
          ]}
        />
      </DashPanel>

      <DashPanel
        delay={0.1}
        title="By campaign"
        actions={
          hasLedger ? (
            <div className="flex items-center gap-3">
              {run ? (
                <span className="hidden text-xs text-muted-foreground sm:inline">
                  As of {when(run.as_of)}
                </span>
              ) : null}
              <RunAttributionButton variant={run ? "outline" : "default"} />
            </div>
          ) : null
        }
      >
        {!hasLedger ? (
          <EmptyCard title="No revenue recorded yet">
            <p>
              Revenue arrives as consented touches on your campaigns and deals
              from the system that owns them. Connect Scalar under{" "}
              <TextLink href="/revenue/policy">Policy and sources</TextLink>, or
              report deals through the API, the CLI or your agent over MCP.
            </p>
          </EmptyCard>
        ) : !run ? (
          <EmptyCard title="Not attributed yet">
            <p>
              {ov.counts.touches} touches and {ov.counts.deals} deals are on
              record. Run attribution to see which campaigns they credit.
            </p>
          </EmptyCard>
        ) : ov.campaigns.length === 0 ? (
          <EmptyCard
            title="No campaign is credited"
            action={<TextLink href={`/revenue/runs/${run.id}`}>See why for each deal</TextLink>}
          >
            <p>
              The latest run found {run.totals.won ?? 0} won deals and credited
              none of them to a campaign.
            </p>
          </EmptyCard>
        ) : (
          <DataTable
            columns={[
              { label: "Campaign" },
              { label: "Product", wide: true },
              { label: "Revenue", align: "right" },
              { label: "Deals", align: "right", wide: true },
              { label: "Proof" },
            ]}
          >
            {ov.campaigns.map((c) => (
              <Row key={`${c.campaign_urn}:${c.currency}`}>
                <Cell className="max-w-[9rem] sm:max-w-[16rem]">
                  <div className="truncate font-medium">{c.name || shortRef(c.campaign_urn)}</div>
                  <div className="truncate font-mono text-[11px] text-muted-foreground">
                    {shortRef(c.campaign_urn)}
                  </div>
                </Cell>
                <Cell wide>
                  <ToneBadge tone="quiet">{CHANNEL_LABEL[c.channel] ?? c.channel}</ToneBadge>
                </Cell>
                <Cell align="right" mono>
                  {formatMinor(c.revenue_minor, c.currency)}
                </Cell>
                <Cell align="right" mono wide>
                  {c.won_outcomes}
                  <span className="text-muted-foreground"> / {c.signed_outcomes} signed</span>
                </Cell>
                <Cell>
                  <ProofBadge status={c.proof} />
                </Cell>
              </Row>
            ))}
          </DataTable>
        )}
        {run ? (
          <ul className="mt-4 space-y-1 text-xs text-muted-foreground">
            {run.limitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
            <li>
              <TextLink href={`/revenue/runs/${run.id}`}>Evidence for every deal</TextLink>
            </li>
          </ul>
        ) : null}
      </DashPanel>
    </div>
  );
}
