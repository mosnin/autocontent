import { api } from "@/lib/api";
import type { AdAccount, AdCampaign } from "@/lib/ads-client";
import { CampaignsClient } from "./CampaignsClient";

// Ad campaigns, the Ads view of Campaigns (campaigns/page.tsx).
export async function AdCampaignsView() {
  let campaigns: AdCampaign[] = [];
  let accounts: AdAccount[] = [];
  try {
    [campaigns, accounts] = await Promise.all([
      api<AdCampaign[]>("/api/v1/ads/campaigns"),
      api<AdAccount[]>("/api/v1/ads/accounts"),
    ]);
  } catch {
    campaigns = [];
    accounts = [];
  }
  const hasAccounts = accounts.some((a) => a.status !== "disconnected");
  return (
    <CampaignsClient
      initial={campaigns}
      accounts={accounts}
      hasAccounts={hasAccounts}
    />
  );
}
