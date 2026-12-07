// Conversion decisions: whether a closed deal may go back to an ad platform
// as an offline conversion. Blocked is the default; each block names its
// reasons. Approving re-checks the policy at that moment. Nothing is sent
// from here: this is the decision record a sender would act on.

import { DashHeading, DashPanel } from "@/components/hub/dashboard-kit";
import { ApproveConversionButton } from "@/components/revenue/actions";
import { Cell, DataTable, EmptyCard, RecordLink, Row, TextLink, ToneBadge, when } from "@/components/revenue/kit";
import { api } from "@/lib/api";
import { formatMinor, reasonLabel, type ConversionRow, type RevenuePolicy } from "@/lib/revenue-client";

export const dynamic = "force-dynamic";

const DESTINATION: Record<string, string> = { google_ads: "Google Ads", meta_ads: "Meta Ads" };

export default async function RevenueConversionsPage() {
  const [rows, policy] = await Promise.all([
    api<ConversionRow[]>("/api/v1/revenue/conversions"),
    api<RevenuePolicy>("/api/v1/revenue/policy"),
  ]);
  return (
    <div className="space-y-8">
      <DashHeading
        as="h1"
        sub={
          policy.deliveries_enabled ? (
            "Conversions are on. Each one still needs consent, evidence and, by your policy, a person."
          ) : (
            <>
              Conversions are off, so every decision is blocked.{" "}
              <TextLink href="/revenue/policy">Change the policy</TextLink>
            </>
          )
        }
      >
        Conversions
      </DashHeading>
      <DashPanel delay={0.05}>
        {rows.length === 0 ? (
          <EmptyCard title="No conversion decisions">
            <p>
              An agent or the API asks for a decision on a won deal. Each one
              lands here as blocked, waiting for you, or approved.
            </p>
          </EmptyCard>
        ) : (
          <DataTable
            columns={[
              { label: "Deal" },
              { label: "Destination", wide: true },
              { label: "Value", align: "right" },
              { label: "Decision" },
              { label: "Updated", wide: true },
            ]}
          >
            {rows.map((c) => (
              <Row key={c.id}>
                <Cell className="min-w-[8rem] max-w-[14rem] whitespace-normal">
                  {c.payload_preview.outcome_ref ? (
                    <RecordLink urn={c.payload_preview.outcome_ref} className="block break-words font-medium">
                      {c.outcome_title || "Untitled deal"}
                    </RecordLink>
                  ) : (
                    <div className="break-words font-medium" title={c.outcome_id}>
                      {c.outcome_title || "Untitled deal"}
                    </div>
                  )}
                  <div className="text-xs text-muted-foreground sm:hidden">{DESTINATION[c.destination]}</div>
                </Cell>
                <Cell wide>{DESTINATION[c.destination] ?? c.destination}</Cell>
                <Cell align="right" mono>
                  {c.payload_preview.value_minor != null
                    ? formatMinor(c.payload_preview.value_minor, c.payload_preview.currency ?? "USD")
                    : "-"}
                </Cell>
                <Cell>
                  {c.state === "approved" ? (
                    <div>
                      <ToneBadge tone="good">Approved</ToneBadge>
                      <div className="mt-1 text-xs text-muted-foreground">{c.approved_by}</div>
                    </div>
                  ) : c.state === "preview" ? (
                    <ApproveConversionButton id={c.id} />
                  ) : (
                    <div className="space-y-1">
                      <ToneBadge tone="bad">Blocked</ToneBadge>
                      <ul className="text-xs text-muted-foreground">
                        {c.blocked_reasons.map((r) => (
                          <li key={r}>{reasonLabel(r)}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </Cell>
                <Cell wide className="whitespace-nowrap text-muted-foreground">{when(c.updated_at)}</Cell>
              </Row>
            ))}
          </DataTable>
        )}
      </DashPanel>
    </div>
  );
}
