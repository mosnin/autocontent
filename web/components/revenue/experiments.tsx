"use client";

import { useState } from "react";
import useSWR from "swr";
import { clientFetch } from "@/lib/client-fetcher";
import { revenueMutate, formatMinor } from "@/lib/revenue-client";
import { reason, type Cohort } from "@/lib/creative-insights";
import { Button } from "@/components/ui/button";

type Version = { reference: string; early_won_buyers: number; buyers: number; per_buyer_cents: number | null };
type Plan = { status: string; completed?: boolean; candidate?: string; control?: string;
  periods: { start: string; ready: string; result: string; versions?: Version[] }[] };
const labels: Record<string,string> = {
  unregistered: "No comparison registered.", observing: "Collecting evidence.", consistent: "The same version led in all three periods. Review before acting.",
  reconsider: "The control led in a later period. Reconsider the original result.",
  inconclusive: "Evidence is inconclusive.", pending: "Waiting for follow up", supported: "Candidate led", reversed: "Control led",
};

export function Experiments({ report }: { report: Cohort }) {
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState("");
  const path = "/experiments/" + encodeURIComponent(report.campaign_id);
  const { data, error, mutate } = useSWR<Plan>(open ? "/api/v1/revenue" + path : null, clientFetch,
    { shouldRetryOnError: false, refreshInterval: 60_000 });
  const proposal = report.comparison;
  const label = (ref: string) => (report.variants.find(v => v.reference === ref)?.label ?? "Version") + " · " + ref.slice(0,8);
  async function register() {
    setPending(true);
    setFailure("");
    try {
      const plan = await revenueMutate<Plan>(path, "POST", { candidate: proposal?.reference, control: proposal?.control });
      await mutate(plan, false);
    } catch { setFailure("Could not register these versions. Refresh the evidence and check your access."); }
    finally { setPending(false); }
  }
  return <div className="space-y-2 border-t pt-3 text-sm">
    <Button variant="outline" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>Track future comparisons</Button>
    {open && <div className="space-y-2">
      <p>Compare the same two versions over three separate 30 day periods. Each allows seven days for outcomes. Results reflect current evidence and do not establish causation. No changes to ads or budgets.</p>
      {error ? <Button variant="outline" onClick={() => void mutate()}>Retry loading comparisons</Button> :
        !data ? <p role="status">Checking registered versions…</p> : <>
          <p role="status">{labels[data.status] ?? reason[data.status]}</p>
          {data.candidate && data.control && <p>Candidate {label(data.candidate)} · Control {label(data.control)}</p>}
          {data.periods.map(p => <div key={p.start} className="space-y-1 border-t py-2">
            <p>From {p.start.slice(0,10)} · Review {p.ready.slice(0,10)} UTC</p>
            <strong>{labels[p.result] ?? reason[p.result]}</strong>
            {p.versions?.map(v => <p key={v.reference}>{label(v.reference)} · {v.early_won_buyers} wins among {v.buyers} buyers · {v.per_buyer_cents == null ? "Value unavailable" : formatMinor(v.per_buyer_cents) + " per buyer"}</p>)}
          </div>)}
          {(data.completed || data.status === "unregistered") && proposal?.status === "retest" && proposal.reference && proposal.control &&
            <div><p>Next comparison begins tomorrow at 00:00 UTC. Candidate {label(proposal.reference)} · Control {label(proposal.control)}</p>
            <Button size="sm" disabled={pending} onClick={register}>{pending ? "Registering…" : "Register these versions"}</Button></div>}
        </>}
      {failure && <p role="alert">{failure}</p>}
    </div>}
  </div>;
}
