// The four places a person works in, plus Settings. Every page in the app
// belongs to one of them, and the sidebar lists only the places. A place's
// other pages are reached from the menu in its view header, never from
// extra sidebar rows.
//
//   Brief      start a campaign and see what needs you
//   Campaigns  every campaign, and the channels, articles, ads and revenue
//              proof that belong to them
//   Calendar   one schedule: the calendar, the render queue and posts
//   Library    every asset, the reusable starting points, and the tools
//              that make new assets
//
// Pure + client-safe: no server-only imports, no React hooks.

export type PlaceId = "brief" | "campaigns" | "calendar" | "library" | "settings";

export interface PlaceItem {
  href: string;
  label: string;
  /** Shown only while paid Ads is on (MARKETER_ADS_ENABLED). */
  ads?: boolean;
  /** Shown only to platform admins. */
  admin?: boolean;
}

export interface PlaceSection {
  /** Omitted for the place's own pages; named for a group under them. */
  label?: string;
  items: PlaceItem[];
}

export interface Place {
  id: PlaceId;
  label: string;
  /** Where the sidebar row goes. */
  home: string;
  /** Path prefixes that belong to this place. Longest match wins. */
  match: string[];
  sections: PlaceSection[];
}

const BRIEF: Place = {
  id: "brief",
  label: "Brief",
  home: "/home",
  match: ["/home", "/ads/approvals"],
  sections: [
    {
      items: [
        { href: "/home", label: "Brief" },
        { href: "/ads/approvals", label: "Approvals", ads: true },
      ],
    },
  ],
};

const CAMPAIGNS: Place = {
  id: "campaigns",
  label: "Campaigns",
  home: "/campaigns",
  match: ["/campaigns", "/ads", "/niches", "/onboarding", "/articles", "/seo-audit", "/revenue"],
  sections: [
    {
      items: [
        { href: "/campaigns", label: "Campaigns" },
        { href: "/niches", label: "Channels" },
        { href: "/articles", label: "Articles" },
        { href: "/seo-audit", label: "SEO audit" },
        { href: "/ads/activity", label: "Ad activity", ads: true },
      ],
    },
    {
      label: "Revenue",
      items: [
        { href: "/revenue", label: "Revenue" },
        { href: "/revenue/runs", label: "Runs" },
        { href: "/revenue/conversions", label: "Conversions" },
        { href: "/revenue/policy", label: "Policy and sources" },
        { href: "/revenue/audit", label: "Audit log" },
      ],
    },
  ],
};

const CALENDAR: Place = {
  id: "calendar",
  label: "Calendar",
  home: "/calendar",
  match: ["/calendar", "/queue", "/scheduled"],
  sections: [{ items: [{ href: "/calendar", label: "Calendar" }] }],
};

const LIBRARY: Place = {
  id: "library",
  label: "Library",
  home: "/library",
  match: [
    "/library", "/templates", "/settings/kits", "/ugc", "/dramas", "/motion",
    "/ad-creatives", "/ads/design", "/ads/headshots",
  ],
  sections: [
    {
      items: [
        { href: "/library", label: "Library" },
        { href: "/templates", label: "Templates" },
        { href: "/settings/kits", label: "Kits" },
      ],
    },
    {
      label: "Make",
      items: [
        { href: "/ugc", label: "UGC ads" },
        { href: "/dramas", label: "Micro-dramas" },
        { href: "/motion", label: "Motion graphics" },
        { href: "/ad-creatives", label: "Ad studio", ads: true },
        { href: "/ads/design", label: "Design agent", ads: true },
        { href: "/ads/headshots", label: "Headshots", ads: true },
      ],
    },
  ],
};

const SETTINGS: Place = {
  id: "settings",
  label: "Settings",
  home: "/settings",
  match: ["/settings", "/connect", "/admin", "/ads/connect"],
  sections: [
    {
      items: [
        { href: "/settings", label: "Settings" },
        { href: "/settings/brand", label: "Brand kit" },
        { href: "/settings/personas", label: "Personas" },
        { href: "/connect", label: "Connect socials" },
        { href: "/ads/connect", label: "Ad accounts", ads: true },
        { href: "/settings/tokens", label: "Tokens" },
        { href: "/settings/webhooks", label: "Webhooks" },
        { href: "/settings/billing", label: "Billing" },
        { href: "/settings/privacy", label: "Privacy" },
      ],
    },
    {
      label: "Admin",
      items: [
        { href: "/admin", label: "Admin console", admin: true },
        { href: "/admin/media", label: "Media", admin: true },
      ],
    },
  ],
};

/** The sidebar's rows, in order. Settings sits in the sidebar footer. */
export const PLACES: Place[] = [BRIEF, CAMPAIGNS, CALENDAR, LIBRARY];

const ALL: Place[] = [...PLACES, SETTINGS];

export function placeById(id: PlaceId): Place {
  return ALL.find((p) => p.id === id) ?? BRIEF;
}

/** Which place owns this path. Longest matching prefix wins; unknown paths
 *  belong to Brief. */
export function placeForPath(pathname: string): Place {
  let best: Place = BRIEF;
  let bestLen = -1;
  for (const place of ALL) {
    for (const prefix of place.match) {
      const hit = pathname === prefix || pathname.startsWith(`${prefix}/`);
      if (hit && prefix.length > bestLen) {
        best = place;
        bestLen = prefix.length;
      }
    }
  }
  return best;
}

/** The place's pages this person can open, with empty groups dropped. */
export function visibleSections(
  place: Place,
  { ads, admin }: { ads: boolean; admin: boolean },
): PlaceSection[] {
  return place.sections
    .map((s) => ({ ...s, items: s.items.filter((i) => (!i.ads || ads) && (!i.admin || admin)) }))
    .filter((s) => s.items.length > 0);
}

/** The page of `place` the path is on: the longest matching href. */
export function currentItem(place: Place, pathname: string): PlaceItem | undefined {
  return place.sections
    .flatMap((s) => s.items)
    .filter((i) => pathname === i.href || pathname.startsWith(`${i.href}/`))
    .sort((a, b) => b.href.length - a.href.length)[0];
}
