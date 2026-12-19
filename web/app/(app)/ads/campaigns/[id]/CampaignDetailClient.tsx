"use client";

import * as React from "react";
import Link from "next/link";
import useSWR from "swr";
import { toast } from "sonner";

import { MarketResearch } from "@/components/hub/market-research";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { clientFetch } from "@/lib/client-fetcher";
import { formatUsd } from "@/lib/format";
import {
  adsKeys,
  changeBudget,
  changeCampaignStatus,
  type AdAccount,
  type AdCampaign,
  type AdMetricsDaily,
} from "@/lib/ads-client";
import { AdStatusBadge } from "../CampaignsClient";

interface Detail {
  campaign: AdCampaign;
  metrics: AdMetricsDaily[];
}

export function CampaignDetailClient({
  initial,
  account = null,
}: {
  initial: Detail;
  account?: AdAccount | null;
}) {
  const id = initial.campaign.id;
  const { data, mutate } = useSWR<Detail>(adsKeys.campaign(id), clientFetch, {
    fallbackData: initial,
    refreshInterval: 30_000,
  });
  const campaign = data?.campaign ?? initial.campaign;
  const metrics = data?.metrics ?? [];

  const [budget, setBudget] = React.useState(
    campaign.daily_budget_usd ?? "",
  );
  const [busy, setBusy] = React.useState<string | null>(null);

  const totals = metrics.reduce(
    (acc, m) => ({
      spend: acc.spend + Number(m.spend_usd),
      revenue: acc.revenue + Number(m.revenue_usd),
      clicks: acc.clicks + m.clicks,
      impressions: acc.impressions + m.impressions,
    }),
    { spend: 0, revenue: 0, clicks: 0, impressions: 0 },
  );
  const roas = !campaign.external_campaign_id && totals.spend > 0 ? totals.revenue / totals.spend : null;

  async function onBudget(e: React.FormEvent) {
    e.preventDefault();
    setBusy("budget");
    try {
      const res = await changeBudget(id, budget || "0");
      if (res.status === "pending_approval") {
        toast.message("Budget change needs approval. Review it under Ads → Approvals.");
      } else {
        toast.success("Budget updated");
      }
      void mutate();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed";
      toast.error(msg.includes("402") ? msg.replace(/^402\s*/, "") : msg);
    } finally {
      setBusy(null);
    }
  }

  async function onStatus(status: "active" | "paused" | "ended") {
    setBusy(status);
    try {
      const res = await changeCampaignStatus(id, status);
      if (res.status === "pending_approval") {
        toast.message(
          status === "paused"
            ? "Pause needs approval. Review it under Ads → Approvals."
            : "Mark active needs approval. Review it under Ads → Approvals.",
        );
      } else {
        toast.success(`Campaign marked ${status} in Autocontent`);
      }
      void mutate();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed";
      toast.error(msg.includes("402") ? msg.replace(/^402\s*/, "") : msg);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-6">
      <Link
        href="/campaigns?view=ads"
        className="inline-flex items-center text-sm text-muted-foreground hover:text-foreground"
      >
        Campaigns
      </Link>

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <h1 className="text-2xl font-semibold tracking-tight">
              {campaign.name}
            </h1>
            <AdStatusBadge
              status={campaign.status}
              externalCampaignId={campaign.external_campaign_id}
            />
          </div>
          <p className="text-sm capitalize text-muted-foreground">
            {campaign.objective || "no objective"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {campaign.status !== "active" && campaign.status !== "ended" && (
            <Button
              size="sm"
              onClick={() => onStatus("active")}
              disabled={busy !== null}
            >
              {busy === "active" ? "…" : "Mark active"}
            </Button>
          )}
          {campaign.status === "active" && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => onStatus("paused")}
              disabled={busy !== null}
            >
              {busy === "paused" ? "…" : "Pause"}
            </Button>
          )}
          {!campaign.external_campaign_id && campaign.status !== "ended" && (
            <Button
              size="sm"
              variant="ghost"
              className="text-muted-foreground hover:text-destructive"
              onClick={() => onStatus("ended")}
              disabled={busy !== null}
            >
              {busy === "ended" ? "…" : "End"}
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Spend" value={formatUsd(totals.spend)} />
        <Stat
          label="ROAS"
          value={roas === null ? "-" : `${roas.toFixed(2)}×`}
        />
        <Stat label="Clicks" value={totals.clicks.toLocaleString()} />
        <Stat label="Impressions" value={totals.impressions.toLocaleString()} />
      </div>

      <Card>
        <CardContent className="pt-6">
          <form onSubmit={onBudget} className="flex flex-wrap items-end gap-3">
            <div className="space-y-1.5">
              {account && (
                <p className="mb-2 text-xs text-muted-foreground">
                  Account:{" "}
                  <span className="font-medium text-foreground">
                    {account.name || account.external_account_id || "Account"}
                  </span>
                  {" · "}
                  {account.daily_cap_usd
                    ? `cap ${formatUsd(account.daily_cap_usd)}/day`
                    : "no daily cap"}
                  {account.monthly_cap_usd
                    ? ` · ${formatUsd(account.monthly_cap_usd)}/month`
                    : ""}
                  {account.killswitch && (
                    <span className="ml-1 font-medium text-destructive">
                      · kill-switch ON
                    </span>
                  )}{" "}
                  <Link
                    className="text-brand underline-offset-2 hover:underline"
                    href="/ads/connect"
                  >
                    Edit guardrails
                  </Link>
                </p>
              )}
              <Label htmlFor="daily-budget">Daily budget</Label>
              <div className="relative w-40">
                <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm text-muted-foreground">
                  $
                </span>
                <Input
                  id="daily-budget"
                  type="number"
                  min="0"
                  step="0.01"
                  inputMode="decimal"
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                  className="pl-6 font-mono tabular-nums"
                />
              </div>
            </div>
            <Button type="submit" disabled={busy !== null}>
              {busy === "budget" ? "…" : "Update budget"}
            </Button>
            <p className="w-full text-xs text-muted-foreground">
              {campaign.external_campaign_id
                ? "Each linked change requires your approval and confirmation from Meta. For an urgent stop, pause in Meta."
                : "Large increases require approval. Account caps and the kill switch still apply."}
            </p>
          </form>
        </CardContent>
      </Card>
      <MarketResearch campaignId={id} />
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <Card>
      <CardContent className="space-y-1 pt-5">
        <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
          {label}
        </p>
        <p className="font-mono text-2xl font-semibold tabular-nums">{value}</p>
      </CardContent>
    </Card>
  );
}
