"use client";

// One campaign: budget progress, lifecycle controls, and the lanes it
// orchestrates (video content, SEO articles, linked ad campaigns).

import * as React from "react";
import Link from "next/link";
import type { AdCampaign } from "@/lib/ads-client";
import { useRouter } from "next/navigation";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { splitDecision } from "@/lib/orbit-reference";
import { campaignMutate, statusBadge } from "../CampaignsClient";
import type { CampaignOverview, Niche } from "@/lib/types";

const KIND_LABEL = { video: "Video content", article: "SEO articles", ad: "Ad campaign", image: "Image posts" } as const;

export function CampaignDetailClient({
  initial,
  niches,
  adCampaigns = [],
}: {
  initial: CampaignOverview;
  niches: Niche[];
  adCampaigns?: AdCampaign[];
}) {
  const router = useRouter();
  const [ov, setOv] = React.useState(initial);
  const [busy, setBusy] = React.useState(false);
  const [reviewing, setReviewing] = React.useState(false);
  const c = ov.campaign;

  const refresh = async () => {
    const res = await fetch(`/api/proxy/api/v1/campaigns/${c.id}`, { cache: "no-store" });
    if (res.ok) setOv(await res.json());
  };

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try {
      await fn();
      toast.success(ok);
      await refresh();
      router.refresh();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const spent = Number(ov.spent_usd);
  const budget = Number(c.budget_usd);
  const { objective, decision } = splitDecision(c.objective);
  const pct = budget > 0 ? Math.min(100, (spent / budget) * 100) : 0;

  // add-lane form state
  const [kind, setKind] = React.useState<"video" | "article" | "ad">("video");
  const [refId, setRefId] = React.useState("");
  const [cadence, setCadence] = React.useState(3);

  const addLane = () =>
    act(async () => {
      if (!refId) throw new Error(kind === "ad" ? "Paste an ad campaign id" : "Pick a channel");
      await campaignMutate(`/api/v1/campaigns/${c.id}/items`, "POST", {
        kind, ref_id: refId, cadence_per_week: cadence,
      });
    }, "Lane added");

  const start = async () => {
    if (!ov.launch_revision || busy) return;
    setBusy(true);
    try {
      const result = await fetch(`/api/proxy/api/v1/campaigns/${c.id}/start`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ expected_revision: ov.launch_revision }),
      });
      setReviewing(false);
      if (result.status === 409) {
        toast.error("This campaign changed. Review the latest plan before starting.");
      } else if (result.ok) {
        toast.success("Campaign running");
      } else {
        toast.error("Could not start this campaign. Check permissions and try again.");
      }
      await refresh();
      router.refresh();
    } catch {
      setReviewing(false);
      toast.error("The result is unknown. Reload the campaign to check its status.");
    } finally {
      setBusy(false);
    }
  };
  const enabled = ov.items.filter((item) => item.enabled);
  const nicheName = (id: string) =>
    niches.find((n) => n.id === id)?.title ?? id.slice(0, 8);
  const adName = (id: string) =>
    adCampaigns.find((c) => c.id === id)?.name ?? "Ad campaign";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 max-w-full">
          <h1 className="flex flex-wrap items-center gap-3 break-words text-2xl font-semibold tracking-tight">
            {c.name} {statusBadge(c.status)}
          </h1>
          {objective && (
            <p className="mt-1 text-sm text-muted-foreground whitespace-pre-wrap break-words">{objective}</p>
          )}
          {decision && (
            <p className="mt-2 text-xs text-muted-foreground">Orbit decision <span className="break-all font-mono select-all">{decision}</span></p>
          )}
        </div>
        <div className="flex gap-2">
          {c.status !== "running" && c.status !== "completed" && (
            <Button disabled={busy} onClick={() => setReviewing(true)}>
              Review and start
            </Button>
          )}
          {c.status === "running" && (
            <Button variant="outline" disabled={busy}
              onClick={() => act(() => campaignMutate(`/api/v1/campaigns/${c.id}/pause`, "POST"), "Campaign paused")}>
              Pause
            </Button>
          )}
        </div>
      </div>

      <Dialog open={reviewing} onOpenChange={(open) => { if (!busy) setReviewing(open); }}>
        <DialogContent className="max-w-[calc(100vw-2rem)] sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Start this campaign?</DialogTitle>
            <DialogDescription>
              Starting lets Marketer generate content and publish through enabled channels. Ad spend has separate limits.
            </DialogDescription>
          </DialogHeader>
          <div className="min-w-0 max-h-[42dvh] overflow-y-auto space-y-2 text-sm">
            <p className="break-words font-medium">{c.name}</p>
            {objective && <p className="whitespace-pre-wrap break-words text-muted-foreground">{objective}</p>}
            {decision && <p className="text-xs text-muted-foreground">Orbit decision <span className="break-all font-mono select-all">{decision}</span></p>}
            <dl className="grid grid-cols-2 gap-2">
              <dt>Content budget</dt><dd className="text-right tabular-nums">${budget.toFixed(2)} USD</dd>
              <dt>Already spent</dt><dd className="text-right tabular-nums">${spent.toFixed(2)} USD</dd>
              <dt>Starts</dt><dd className="text-right">{new Date(c.starts_at) > new Date() ? new Date(c.starts_at).toLocaleString() : "When enabled"}</dd>
              <dt>Ends</dt><dd className="text-right">{c.ends_at ? new Date(c.ends_at).toLocaleString() : "No end date"}</dd>
            </dl>
            {enabled.length ? (
              <ul aria-label="Enabled lanes" className="space-y-1">
                {enabled.map((item) => (
                  <li key={item.id} className="break-words text-muted-foreground">
                    {KIND_LABEL[item.kind]} · {item.kind === "ad" ? adName(item.ref_id) : nicheName(item.ref_id)}
                    {item.kind !== "ad" && ` · ${item.cadence_per_week} per week`}
                  </li>
                ))}
              </ul>
            ) : <p className="text-muted-foreground">No enabled lanes. Adding one later can start work.</p>}
            {!ov.launch_revision && <p role="alert">Update the Marketer API to review the current campaign before starting.</p>}
          </div>
          <DialogFooter className="gap-2 sm:gap-0">
            <Button variant="outline" disabled={busy} onClick={() => setReviewing(false)}>Cancel</Button>
            <Button disabled={busy || !ov.launch_revision} onClick={start}>Start campaign</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Budget</CardTitle>
          <CardDescription>
            Generation credits spent by this campaign. It completes
            automatically at the budget or the end date.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-2">
          <Progress value={pct} />
          <div className="flex justify-between text-sm">
            <span className="font-mono tabular-nums">${spent.toFixed(2)} spent</span>
            <span className="text-muted-foreground">
              of ${budget.toFixed(2)}
              {c.ends_at ? ` · ends ${new Date(c.ends_at).toLocaleDateString()}` : ""}
            </span>
          </div>
          <p className="text-xs text-muted-foreground">
            {ov.videos_total} videos · {ov.articles_total} articles produced
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Lanes</CardTitle>
          <CardDescription>
            What this campaign runs. Video lanes generate and post to the
            channel&apos;s socials; article lanes produce SEO content; ad lanes
            link a governed ad campaign for one view of the push.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {ov.items.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No lanes yet - add one below.
            </p>
          )}
          {ov.items.map((item) => (
            <div key={item.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3">
              <div className="text-sm">
                <span className="font-medium">{KIND_LABEL[item.kind]}</span>{" "}
                <span className="text-muted-foreground">
                  {item.kind === "ad" ? adName(item.ref_id) : nicheName(item.ref_id)}
                  {item.kind !== "ad" && ` · ${item.cadence_per_week}/week`}
                </span>
                {!item.enabled && <Badge variant="outline" className="ml-2">off</Badge>}
              </div>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => act(
                    () => campaignMutate(`/api/v1/campaigns/${c.id}/items/${item.id}`, "PATCH",
                      { enabled: !item.enabled }),
                    item.enabled ? "Lane paused" : "Lane enabled")}>
                  {item.enabled ? "Turn off" : "Turn on"}
                </Button>
                <Button size="sm" variant="ghost" disabled={busy}
                  onClick={() => act(
                    () => campaignMutate(`/api/v1/campaigns/${c.id}/items/${item.id}`, "DELETE"),
                    "Lane removed")}>
                  Remove
                </Button>
              </div>
            </div>
          ))}

          <div className="grid gap-3 rounded-md border border-dashed p-3 sm:grid-cols-4">
            <div className="space-y-1.5">
              <Label htmlFor="lane-kind">Lane</Label>
              <select id="lane-kind" value={kind}
                onChange={(e) => { setKind(e.target.value as typeof kind); setRefId(""); }}
                className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm">
                <option value="video">Video content</option>
                <option value="article">SEO articles</option>
                <option value="ad">Link ad campaign</option>
              </select>
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="lane-ref">
                {kind === "ad" ? "Ad campaign" : "Channel"}
              </Label>
              {kind === "ad" ? (
                <select id="lane-ref" value={refId}
                  onChange={(e) => setRefId(e.target.value)}
                  className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm">
                  <option value="">
                    {adCampaigns.length === 0
                      ? "No ad campaigns yet"
                      : "Pick an ad campaign…"}
                  </option>
                  {adCampaigns.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
              ) : (
                <select id="lane-ref" value={refId}
                  onChange={(e) => setRefId(e.target.value)}
                  className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm">
                  <option value="">
                    {niches.length === 0 ? "No channels yet" : "Pick a channel…"}
                  </option>
                  {niches.map((n) => (
                    <option key={n.id} value={n.id}>{n.title}</option>
                  ))}
                </select>
              )}
              {kind === "ad" && adCampaigns.length === 0 && (
                <p className="mt-1 text-xs text-muted-foreground">
                  <Link className="font-medium text-brand underline-offset-2 hover:underline" href="/campaigns?view=ads">
                    Create an ad campaign
                  </Link>{" "}
                  to link it here.
                </p>
              )}
              {kind !== "ad" && niches.length === 0 && (
                <p className="mt-1 text-xs text-muted-foreground">
                  <Link className="font-medium text-brand underline-offset-2 hover:underline" href="/onboarding">
                    Create a channel
                  </Link>{" "}
                  to add this lane.
                </p>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="lane-cadence">Per week</Label>
              <Input id="lane-cadence" type="number" min={1} max={56}
                value={cadence} disabled={kind === "ad"}
                onChange={(e) => setCadence(Number(e.target.value))} />
            </div>
            <div className="sm:col-span-4">
              <Button onClick={addLane} disabled={busy}>Add lane</Button>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
