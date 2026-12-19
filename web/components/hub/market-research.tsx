"use client";

import * as React from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Observation = {
  domain: string;
  profile: Record<string, string>;
  changes: Record<string, { previous: string; current: string }>;
  state: "observed" | "unverified" | "stale";
  observed_at: string;
  call_id: string;
  cost_micros: number | null;
  objections: { objection: string; buyers: number }[];
  proposed_test: string | null;
  claim_hold: boolean;
  cohort: { start: string; end_exclusive: string; qualified: number } | null;
};

export function MarketResearch({ campaignId }: { campaignId?: string }) {
  const [result, setResult] = React.useState<Observation | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const request = React.useRef<{ domain: string; id: string } | null>(null);
  const credential = React.useRef<HTMLInputElement>(null);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !credential.current) return;
    const domain = String(new FormData(event.currentTarget).get("domain")).trim().toLowerCase();
    const savedOnly = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "saved";
    const token = savedOnly ? "" : credential.current.value.trim();
    credential.current.value = "";
    if (!savedOnly && !token) {
      setError("Enter your own Treg token to buy a new observation.");
      return;
    }
    if (!request.current || request.current.domain !== domain) {
      request.current = { domain, id: crypto.randomUUID() };
    }
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const response = await fetch("/api/proxy/api/v1/research/market", {
        method: "POST",
        cache: "no-store",
        redirect: "error",
        headers: { "Content-Type": "application/json", ...(token ? { "X-Treg-Token": token } : {}) },
        body: JSON.stringify({
          request_id: request.current.id, saved_only: savedOnly, campaign_id: campaignId, domain, max_cost_micros: 10000,
        }),
      });
      const data = await response.json();
      if (!response.ok) {
        setError(typeof data.detail === "string" ? data.detail : "Enter a company domain such as example.com.");
        return;
      }
      setResult(data);
      if (!savedOnly) request.current = null;
    } catch {
      setError("Could not confirm the lookup. Retry the same domain here to reuse this request.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="w-full rounded-xl border border-border bg-card p-4 text-sm text-card-foreground">
      <summary className="cursor-pointer font-medium">Research a competitor with Treg</summary>
      <p className="mt-3 text-xs text-muted-foreground">
        Use your own Treg account. Marketer sends the domain and clears your token after submission.
        We save the company profile and receipt. Each new lookup costs up to $0.01.
      </p>
      <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={submit} autoComplete="off">
        <label className="flex min-w-0 flex-1 basis-40 flex-col gap-1.5">
          Company domain
          <Input name="domain" required placeholder="example.com" disabled={busy} maxLength={253} />
        </label>
        <label className="flex min-w-0 flex-1 basis-40 flex-col gap-1.5">
          Treg token
          <Input type="password" autoComplete="off" minLength={8} maxLength={512} ref={credential} disabled={busy} />
        </label>
        <Button type="submit" variant="outline" value="saved" disabled={busy}>Open saved</Button>
        <Button type="submit" value="buy" disabled={busy}>{busy ? "Checking…" : "Look up for ≤ $0.01"}</Button>
      </form>
      {error && <p role="alert" className="mt-3 text-destructive">{error}</p>}
      {result && (
        <div role="status" className="mt-4 space-y-3 border-t pt-4">
          <p className="font-medium">{result.domain} · {result.state}</p>
          {result.state === "observed" ? (
            <dl className="grid gap-2 sm:grid-cols-2">
              {Object.entries(result.profile).map(([field, value]) => (
                <div key={field}>
                  <dt className="capitalize text-muted-foreground">{field}</dt>
                  <dd className="break-words">{value}
                    {result.changes[field] && <span> · previously {result.changes[field].previous}</span>}
                  </dd>
                </div>
              ))}
            </dl>
          ) : <p>No current matching profile. Verify the company before using this information.</p>}
          {result.cohort && (
            <div className="space-y-1 border-t pt-3">
              <h4 className="font-medium">Your buyer feedback</h4>
              <p className="text-xs text-muted-foreground">
                Cohort beginning {result.cohort.start.slice(0, 10)} · {result.cohort.qualified} qualified
              </p>
              {result.objections.length === 0 && <p>No recurring objections in this cohort.</p>}
              {result.objections.map((o) => <p key={o.objection}>{o.objection} · {o.buyers} buyers</p>)}
              {result.claim_hold && <p>Resolve the open claim review before testing new copy.</p>}
              {result.proposed_test && <p>Suggested test based on buyer feedback. {result.proposed_test}</p>}
            </div>
          )}
          <p className="break-all text-xs text-muted-foreground">
            Treg · {new Date(result.observed_at).toLocaleDateString()} · {result.call_id} · {" "}
            {result.cost_micros === null ? "Cost unreported" : "$" + (result.cost_micros / 1000000).toFixed(6)}
          </p>
        </div>
      )}
    </details>
  );
}
