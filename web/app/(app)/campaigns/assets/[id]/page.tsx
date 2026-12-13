import { notFound, redirect } from "next/navigation";

import { api } from "@/lib/api";

export const dynamic = "force-dynamic";

// A Studio asset's Admetos object URL (urn:admetos:marketer:asset:<id>)
// opens the campaign it was made for. An asset made outside a campaign
// opens the campaigns list. It renders nothing of its own.
export default async function StudioAssetPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let asset: { campaign_id: string | null };
  try {
    asset = await api<{ campaign_id: string | null }>(
      `/api/v1/studio/assets/${encodeURIComponent(id)}`,
    );
  } catch {
    notFound();
  }
  redirect(asset.campaign_id ? `/campaigns/${asset.campaign_id}` : "/campaigns");
}
