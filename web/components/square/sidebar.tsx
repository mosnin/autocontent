"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { AccountAvatar } from "@/components/user-avatar";
import { CalendarClock, Home, Image, Megaphone, QuestionCircle, Search, Settings } from "@/components/jiggicons";
import type { JiggiconComponent } from "jiggicons-react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { Logo } from "@/components/marketing/nav/logo";
import { openCommandPalette } from "@/components/command-palette";
import { PLACES, placeForPath, type PlaceId } from "@/lib/places";
import { cn } from "@/lib/utils";
import useSWR from "swr";
import { clientFetch } from "@/lib/client-fetcher";
import { formatUsd } from "@/lib/format";

export const PLACE_ICONS: Record<PlaceId, JiggiconComponent> = {
  brief: Home,
  campaigns: Megaphone,
  calendar: CalendarClock,
  library: Image,
  settings: Settings,
};

const bottomNavItems = [
  // Opens in a new tab: the FAQ lives on the marketing site, and Help must
  // never eject someone out of the app they were working in.
  { title: "Help", icon: QuestionCircle, href: "/resources/faq", newTab: true },
  { title: "Settings", icon: Settings, href: "/settings" },
];

export function SquareSidebar({
  account,
  ...props
}: React.ComponentProps<typeof Sidebar> & {
  account?: React.ReactNode;
}) {
  const pathname = usePathname();
  const active = placeForPath(pathname);
  return (
    // On the window canvas beside the inset card: no rule, 30px rows, 12px
    // section labels. Layout adapted from yoji (Apache-2.0; see
    // THIRD_PARTY_NOTICES.md).
    <Sidebar collapsible="offcanvas" variant="inset" {...props}>
      <SidebarHeader className="px-2 pb-2 pt-1">
        <div className="flex w-full items-center justify-between">
          <Logo href="/home" />
          <button
            aria-label="Search"
            className="border-border text-muted-foreground hover:bg-muted hover:text-foreground focus-ring inline-flex size-10 items-center justify-center rounded-full border transition-colors"
            onClick={openCommandPalette}
            type="button"
          >
            <Search className="size-3.5" />
          </button>
        </div>
      </SidebarHeader>

      <SidebarContent className="px-0">
        <SidebarGroup className="p-0">
          <SidebarGroupContent>
            <SidebarMenu className="gap-0.5">
              {PLACES.map((place) => {
                const Icon = PLACE_ICONS[place.id];
                const isActive = place.id === active.id;
                return (
                  <SidebarMenuItem key={place.id}>
                    <SidebarMenuButton
                      asChild
                      className={cn(
                        "app-nav-row",
                        isActive &&
                          "bg-foreground text-background hover:bg-foreground hover:text-background",
                      )}
                      isActive={isActive}
                    >
                      <Link href={place.home}>
                        <Icon aria-hidden />
                        <span className="truncate">{place.label}</span>
                      </Link>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                );
              })}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>

      <SidebarFooter className="px-0 pb-1">
        <SidebarMenu>
          {bottomNavItems.map((item) => (
            <SidebarMenuItem key={item.title}>
              <SidebarMenuButton
                asChild
                className={cn(
                  "app-nav-row font-normal",
                  item.href === "/settings" && active.id === "settings" && "bg-background text-foreground shadow-xs",
                )}
                isActive={item.href === "/settings" && active.id === "settings"}
              >
                <Link
                  href={item.href}
                  rel={"newTab" in item && item.newTab ? "noreferrer" : undefined}
                  target={"newTab" in item && item.newTab ? "_blank" : undefined}
                >
                  <item.icon aria-hidden className="text-muted-foreground" />
                  <span className="truncate">{item.title}</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          ))}
        </SidebarMenu>

        <div className="app-account group-data-[collapsible=icon]:hidden">
          {account ?? <AccountAvatar />}
          <CreditFooterLink />
        </div>
      </SidebarFooter>
    </Sidebar>
  );
}

/**
 * The shell's ambient money affordance: the actual balance, always visible,
 * linking to billing. Falls back to a plain "Credits" link until the number
 * loads; renders nothing extra when billing is disabled (self-hosted).
 */
function CreditFooterLink() {
  const { data } = useSWR<{ balance_usd: string; billing_enabled: boolean }>(
    "/api/v1/billing/balance?limit=1",
    clientFetch,
    { refreshInterval: 60_000 },
  );
  if (data && !data.billing_enabled) {
    return (
      <Link href="/settings/billing" className="text-sm font-medium hover:underline">
        Billing
      </Link>
    );
  }
  const balance = data ? Number(data.balance_usd) : null;
  return (
    <Link
      href="/settings/billing"
      className="text-sm font-medium tabular-nums hover:underline"
      title="Your prepaid credit — click to top up"
    >
      {balance === null ? "Credits" : `${formatUsd(balance)} credit`}
    </Link>
  );
}
