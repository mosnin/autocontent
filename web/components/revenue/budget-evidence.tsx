"use client";

import { Button } from "@/components/ui/button";
import * as React from "react";
import Link from "next/link";
import useSWR from "swr";
import { clientFetch } from "@/lib/client-fetcher";
import { budgetSummary, formatMinor, type BudgetEvidence } from "@/lib/revenue-client";

/** Load on demand. A missing proof never changes the authority of the spend guard. */
export function BudgetEvidenceDetails({ campaignId }: { campaignId: string }) {
  const [open, setOpen] = React.useState(false);
  const campaign = "urn:admetos:marketer:ad_campaign:" + campaignId;
  const key = "/api/v1/revenue/proof?campaign_urn=" + encodeURIComponent(campaign);
  const { data, error, isValidating, mutate } = useSWR<BudgetEvidence>(
    open ? key : null, clientFetch, { refreshInterval: 30_000, shouldRetryOnError: false },
  );
  const proof = !error && data?.campaign_urn === campaign ? data : null;
  return (
    <details className="mt-1 max-w-80 whitespace-normal text-xs font-normal"
      onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-brand">Check booked revenue</summary>
      {open && (
        <div className="mt-2 space-y-1 text-muted-foreground" aria-live="polite">
          {isValidating ? <p>Checking current evidence…</p> : !proof ? (
            <p>Revenue evidence unavailable.</p>
          ) : (
            <>
              <p className="font-medium text-foreground">{budgetSummary(proof, campaign)}</p>
              {proof.needs_refresh === false && proof.period_start && proof.period_end_exclusive && (
                <>
                  <p>{proof.period_start.slice(0, 10)} until {proof.period_end_exclusive.slice(0, 10)} at 00:00 UTC, excluding that day.</p>
                  <p>Spend {proof.spend_minor == null ? "unavailable" : formatMinor(proof.spend_minor, proof.spend_currency)}
                    {" · "}Touch lookback {proof.touch_window_days} days</p>
                  {proof.run_as_of && <p>Run {new Date(proof.run_as_of).toUTCString()}</p>}
                </>
              )}
              {proof.reasons?.map((reason, i) => <p key={i}>{reason}</p>)}
              <Link className="block text-brand underline" href={proof.run_id && !proof.needs_refresh
                ? "/revenue/runs/" + encodeURIComponent(proof.run_id) : "/revenue"}>
                {proof.run_id && !proof.needs_refresh ? "Inspect deal evidence" : "Open attribution"}
              </Link>
            </>
          )}
          <Button variant="link" size="sm" type="button" className="text-brand underline" disabled={isValidating}
            onClick={() => void mutate()}>Check again</Button>
        </div>
      )}
    </details>
  );
}
