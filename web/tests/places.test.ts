// The sidebar is four places plus Settings, and every page a person could
// reach from the old six-product sidebar still belongs to one of them.
import assert from "node:assert/strict";
import { test } from "node:test";

import { PLACES, currentItem, placeForPath, visibleSections } from "../lib/places";

test("the sidebar lists Brief, Campaigns, Calendar and Library", () => {
  assert.deepEqual(PLACES.map((p) => p.label), ["Brief", "Campaigns", "Calendar", "Library"]);
});

test("each page belongs to the place that holds its job", () => {
  const cases: Record<string, string> = {
    "/home": "brief",
    "/ads/approvals": "brief",
    "/campaigns/abc": "campaigns",
    "/ads/campaigns/abc": "campaigns",
    "/niches/abc/edit": "campaigns",
    "/articles": "campaigns",
    "/seo-audit": "campaigns",
    "/revenue/runs/abc": "campaigns",
    "/calendar": "calendar",
    "/queue/abc": "calendar",
    "/library": "library",
    "/templates": "library",
    "/settings/kits": "library",
    "/ugc": "library",
    "/ads/design": "library",
    "/ads/headshots": "library",
    "/settings/brand": "settings",
    "/ads/connect": "settings",
    "/admin/media": "settings",
    "/connect": "settings",
  };
  for (const [path, place] of Object.entries(cases)) {
    assert.equal(placeForPath(path).id, place, path);
  }
});

test("pages behind the Ads flag or admin role are listed only when allowed", () => {
  const settings = placeForPath("/settings");
  const plain = visibleSections(settings, { ads: false, admin: false }).flatMap((s) => s.items.map((i) => i.href));
  assert.ok(!plain.includes("/ads/connect"));
  assert.ok(!plain.includes("/admin"));
  const all = visibleSections(settings, { ads: true, admin: true }).flatMap((s) => s.items.map((i) => i.href));
  assert.ok(all.includes("/ads/connect"));
  assert.ok(all.includes("/admin"));
});

test("the current page is the longest matching href", () => {
  const campaigns = placeForPath("/revenue/runs/abc");
  assert.equal(currentItem(campaigns, "/revenue/runs/abc")?.label, "Runs");
  assert.equal(currentItem(campaigns, "/revenue")?.label, "Revenue");
});
