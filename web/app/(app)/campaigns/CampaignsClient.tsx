"use client";

// Campaigns: orchestrate Studio content, Press SEO, and Ads together
// against a time window and a content-credit budget.

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { toastActionError } from "@/lib/errors";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { hubCardClass } from "@/components/hub/primitives";
import { CampaignsTable } from "@/components/square/campaigns-table";
import type { Campaign, Niche } from "@/lib/types";

export function statusBadge(status: Campaign["status"]) {
  const variant =
    status === "running" ? "default" : status === "completed" ? "secondary" : "outline";
  return <Badge variant={variant}>{status}</Badge>;
}

export async function campaignMutate(path: string, method: string, body?: unknown) {
  const res = await fetch(`/api/proxy${path}`, {
    method,
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.status === 204 ? null : res.json();
}

export function CampaignsClient({
  initial,
  niches,
  creating,
}: {
  initial: Campaign[];
  niches: Niche[];
  /** The view header's "New campaign" opens the form here (?new=1). */
  creating: boolean;
}) {
  const router = useRouter();
  const [name, setName] = React.useState("");
  const [objective, setObjective] = React.useState("");
  const [budget, setBudget] = React.useState("50");
  const [endsAt, setEndsAt] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const creation = React.useRef<{ input: string; request: string } | null>(null);

  const create = async () => {
    if (!name.trim()) {
      toast.error("Name the campaign");
      return;
    }
    setBusy(true);
    try {
      const draft = {
        name: name.trim(),
        objective,
        budget_usd: budget || "50",
        ends_at: endsAt ? new Date(endsAt).toISOString() : null,
      };
      // Keep the request ID in this form for a retry after a lost reply.
      const input = JSON.stringify(draft);
      if (creation.current?.input !== input) {
        creation.current = { input, request: crypto.randomUUID() };
      }
      const campaign = await campaignMutate("/api/v1/campaigns", "POST", {
        ...draft, request_id: creation.current.request,
      });
      creation.current = null;
      toast.success("Draft created. Add lanes and review before starting.");
      router.push(`/campaigns/${campaign.id}`);
    } catch (e) {
      toastActionError(e instanceof Error ? e.message : undefined, "Couldn't create the campaign");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      {creating ? (
      <Card className={hubCardClass}>
        <CardContent className="space-y-3 pt-6">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="cmp-name">Name</Label>
              <Input id="cmp-name" value={name} autoFocus
                onChange={(e) => setName(e.target.value)}
                placeholder="Q3 product launch" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cmp-budget">Credit budget (USD)</Label>
              <Input id="cmp-budget" type="number" min="0.01" step="0.01"
                value={budget} onChange={(e) => setBudget(e.target.value)} />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="cmp-objective">Objective (optional)</Label>
              <Textarea id="cmp-objective" rows={2} value={objective}
                onChange={(e) => setObjective(e.target.value)}
                placeholder="Drive signups for the summer launch" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cmp-ends">Ends (optional)</Label>
              <Input id="cmp-ends" type="date" value={endsAt}
                onChange={(e) => setEndsAt(e.target.value)} />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={create} disabled={busy}>Create campaign</Button>
            <Button asChild variant="ghost">
              <Link href="/campaigns">Cancel</Link>
            </Button>
          </div>
          {niches.length === 0 && (
            <p className="text-xs text-muted-foreground">
              Campaign lanes pull from your existing channels.{" "}
              <Link className="font-medium text-brand underline-offset-2 hover:underline" href="/onboarding">
                Create a channel first
              </Link>
            </p>
          )}
        </CardContent>
      </Card>
      ) : null}

      <CampaignsTable campaigns={initial} />
    </div>
  );
}
