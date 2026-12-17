"use client";

import { useState } from "react";
import useSWR from "swr";
import { clientFetch } from "@/lib/client-fetcher";
import { formatMinor, revenueMutate } from "@/lib/revenue-client";
import { Button } from "@/components/ui/button";

type Variant = {
  campaign_id: string; campaign: string; creative_id: string; label: string;
  reference: string | null; fingerprint: string;
};
type Cohort = {
  campaign_id: string; start: string; end_exclusive: string; spend_cents: number; spend_days: number;
  cost_per_qualified_cents: number | null; qualified: number; status: string; followup_days: number;
  recurring: { buyers: number; objection: string }[];
  variants: { label: string; reference: string; responses: number; qualified: number;
    late: number; maturing: number; objections: number; disqualified: number }[];
};

function Results({ campaign }: { campaign: string }) {
  const { data, error, isValidating, mutate } = useSWR<Cohort>(
    "/api/v1/revenue/opportunities/" + encodeURIComponent(campaign), clientFetch,
    { refreshInterval: 60_000, shouldRetryOnError: false },
  );
  if (error) return <p role="status">Opportunity data unavailable. <Button variant="outline" size="sm" onClick={() => void mutate()}>Retry</Button></p>;
  if (!data || isValidating || data.campaign_id !== campaign) return <p role="status">Checking evidence…</p>;
  const items = [
    ["Qualified in " + data.followup_days + " days", String(data.qualified)],
    ["Campaign spend", data.spend_days === 30 ? formatMinor(data.spend_cents) : "Incomplete"],
    ["Cost per qualified opportunity", data.cost_per_qualified_cents == null ? "Unavailable" : formatMinor(data.cost_per_qualified_cents)],
  ];
  return (
    <section className="space-y-3">
      <p className="text-xs text-muted-foreground">Responses from {data.start.slice(0, 10)} until {data.end_exclusive.slice(0, 10)} at 00:00 UTC, excluding that day. Current decisions apply.</p>
      <dl className="grid gap-3 border-y py-3 sm:grid-cols-3">
        {items.map(([label, value]) => <div key={label}>
          <dt className="text-xs text-muted-foreground">{label}</dt>
          <dd className="text-lg font-semibold tabular-nums">{value}</dd>
        </div>)}
      </dl>
      {data.status !== "Measured" && <p className="text-sm">{data.status}. The cost is withheld.</p>}
      {data.recurring.map(r => <p key={r.objection} className="text-sm font-medium">
        Review {r.objection} · {r.buyers} buyers raised this objection.
      </p>)}
      {data.variants.length > 0 && <div className="overflow-x-auto">
        <table className="w-full text-right text-xs tabular-nums">
          <thead><tr className="border-b text-muted-foreground">
            <th className="py-2 text-left font-medium">Creative</th>
            {["Responses", "Qualified", "Late", "Disqualified", "Objections", "Maturing"].map(x =>
              <th key={x} className="px-2 font-medium">{x}</th>)}
          </tr></thead>
          <tbody>{data.variants.map(v => <tr key={v.reference} className="border-b">
            <th className="max-w-64 break-words py-2 text-left font-medium">{v.label} · {v.reference.slice(0, 8)}</th>
            {[v.responses,v.qualified,v.late,v.disqualified,v.objections,v.maturing].map((n, i) =>
              <td key={i} className="px-2">{n}</td>)}
          </tr>)}</tbody>
        </table>
      </div>}
      <p className="text-xs text-muted-foreground">Maturing responses fall after the cohort cutoff. Late qualifications fall outside the {data.followup_days} day window. Spend covers the whole campaign.</p>
      <Button size="sm" variant="outline" onClick={() => void mutate()}>Refresh evidence</Button>
    </section>
  );
}

export function Opportunities() {
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const { data, error, mutate } = useSWR<Variant[]>(open ? "/api/v1/revenue/variants" : null, clientFetch,
    { shouldRetryOnError: false });
  const selected = data?.find(v => v.creative_id === choice);
  async function issue() {
    if (!selected || busy) return;
    setBusy(true);
    setNotice("");
    try {
      const { campaign_id, creative_id, fingerprint } = selected;
      await revenueMutate("/variants", "POST", { campaign_id, creative_id, fingerprint });
      await mutate();
    } catch { setNotice("Could not issue the reference. Reload the list and try again."); }
    finally { setBusy(false); }
  }
  return (
    <details className="min-w-0 space-y-4 rounded-lg border p-4" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-medium">Qualified opportunities</summary>
      {open && (error ? <p>Creative list unavailable. <Button size="sm" onClick={() => void mutate()}>Reload</Button></p>
        : !data ? <p>Loading creatives…</p> : !data.length ? <p className="text-sm">Connect a workspace and assign a creative to an ad campaign to begin.</p>
        : <>
          <label className="block text-sm">Campaign and creative
            <select className="mt-1 block h-9 w-full rounded-md border bg-background px-2"
              disabled={busy} value={choice} onChange={e => { setChoice(e.target.value); setNotice(""); }}>
              <option value="">Choose an ad creative</option>
              {data.map(v => <option key={v.creative_id} value={v.creative_id}>{v.campaign} · {v.label} · {v.fingerprint.slice(0, 6)}</option>)}
            </select>
          </label>
          {selected && <>
            {selected.reference ? <label className="block text-xs text-muted-foreground">Reference for the form integration
              <input className="mt-1 w-full rounded border bg-background p-2 font-mono text-foreground"
                value={selected.reference} readOnly onFocus={e => e.target.select()} />
            </label> : <Button type="button" disabled={busy} size="sm" onClick={issue}>Issue creative reference</Button>}
            <p className="text-xs text-muted-foreground">The form must pass this reference and an explicit attribution grant to Scalar. Issuing a reference does not change a live campaign.</p>
            {notice && <p role="status">{notice} <button onClick={() => void mutate()} className="underline">Reload list</button></p>}
            <Results key={selected.reference ?? selected.creative_id} campaign={selected.campaign_id} />
          </>}
        </>)}
    </details>
  );
}
