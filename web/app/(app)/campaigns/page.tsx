import { api } from "@/lib/api";
import type { AdsOverview } from "@/lib/ads-client";
import type { Campaign, Niche } from "@/lib/types";
import { ViewLinks } from "@/components/square/view-links";
import { AdCampaignsView } from "../ads/campaigns/AdCampaignsView";
import { CampaignsClient } from "./CampaignsClient";

export const dynamic = "force-dynamic";

// One Campaigns place. Ad campaigns are its Ads view while paid Ads is on;
// /ads and /ads/campaigns redirect here (next.config.js).
async function adsEnabled(): Promise<boolean> {
  try {
    const ov = await api<AdsOverview>("/api/v1/ads/overview");
    return Boolean(ov?.enabled);
  } catch {
    return false;
  }
}

export default async function CampaignsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const [{ view, new: creating }, ads] = await Promise.all([searchParams, adsEnabled()]);
  const current = ads && view === "ads" ? "ads" : undefined;

  return (
    <div className="space-y-6">
      {ads ? (
        <ViewLinks
          base="/campaigns"
          current={current}
          label="Campaign views"
          views={[{ label: "Campaigns" }, { value: "ads", label: "Ads" }]}
        />
      ) : null}
      {current === "ads" ? <AdCampaignsView /> : <CampaignList creating={creating === "1"} />}
    </div>
  );
}

async function CampaignList({ creating }: { creating: boolean }) {
  const [campaigns, niches] = await Promise.all([
    api<Campaign[]>("/api/v1/campaigns"),
    api<Niche[]>("/api/v1/niches"),
  ]);
  return <CampaignsClient creating={creating} initial={campaigns} niches={niches} />;
}
