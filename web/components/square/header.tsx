"use client";

import { Fragment, Suspense } from "react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import useSWR from "swr";
import { ChevronDown } from "@/components/jiggicons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { ThemeToggle } from "@/components/square/theme-toggle";
import { openCommandPalette } from "@/components/command-palette";
import { currentItem, placeForPath, visibleSections } from "@/lib/places";
import { PLACE_ICONS } from "@/components/square/sidebar";
import { useAdsEnabled } from "@/lib/use-ads-enabled";
import { clientFetch } from "@/lib/client-fetcher";
import { cn } from "@/lib/utils";

export function SquareHeader() {
  const pathname = usePathname();
  const active = placeForPath(pathname);
  const ads = useAdsEnabled();
  // Admin pages are listed only for admins; everyone else never sees a
  // door that opens onto "Not authorized".
  const { data: me } = useSWR<{ role?: string }>("/api/v1/users/me", clientFetch, {
    revalidateOnFocus: false,
  });
  const sections = visibleSections(active, { ads, admin: me?.role === "admin" });
  const pages = sections.flatMap((s) => s.items);
  const page = currentItem(active, pathname);
  const label = page?.label ?? active.label;
  const Icon = PLACE_ICONS[active.id];

  return (
    // The view header: one 52px row, the title and the product it sits in,
    // then the actions (app/app-shell.css).
    <header className="app-view-header w-full shrink-0">
      <div className="flex min-w-0 items-center gap-1 sm:gap-3">
        <SidebarTrigger className="-ml-2 rounded-full" />
        <div className="flex min-w-0 items-center gap-2">
          <Icon className="text-muted-foreground hidden sm:block size-4 shrink-0" />
          {pages.length > 1 ? (
            // The place's other pages live here, not in the sidebar.
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button className="-ml-2 min-w-0 gap-1" pill size="sm" variant="ghost">
                  <span className="truncate">{label}</span>
                  <ChevronDown aria-hidden className="text-muted-foreground size-3.5 shrink-0" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="min-w-52">
                {sections.map((section, i) => (
                  <Fragment key={section.label ?? "pages"}>
                    {i > 0 ? <DropdownMenuSeparator /> : null}
                    {section.label ? <DropdownMenuLabel>{section.label}</DropdownMenuLabel> : null}
                    {section.items.map((item) => (
                      <DropdownMenuItem asChild key={item.href}>
                        <Link
                          aria-current={item.href === page?.href ? "page" : undefined}
                          className={cn(item.href === page?.href && "font-medium")}
                          href={item.href}
                        >
                          {item.label}
                        </Link>
                      </DropdownMenuItem>
                    ))}
                  </Fragment>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <span className="truncate text-sm font-medium tracking-tight">{label}</span>
          )}
          {label !== active.label ? (
            <span className="app-view-sub hidden truncate sm:inline">{active.label}</span>
          ) : null}
        </div>
      </div>

      <div className="flex items-center gap-1 sm:gap-2">
        <button
          type="button"
          onClick={openCommandPalette}
          className="border-border bg-background text-muted-foreground hover:bg-muted hover:text-foreground focus-ring hidden items-center gap-2 rounded-full border px-4 py-2 text-xs font-medium transition-colors sm:flex"
        >
          Search
          <kbd className="border-border rounded-full border px-1.5 py-0.5 font-mono text-[10px]">
            ⌘K
          </kbd>
        </button>
        <ThemeToggle />
        <Suspense fallback={null}>
          <PrimaryAction pathname={pathname} />
        </Suspense>
      </div>
    </header>
  );
}

// The primary action follows the page you're on: "New article" on
// Articles, "New ad campaign" on ad campaigns (the Ads view of Campaigns
// included), "New campaign" in Campaigns. Elsewhere the page carries its
// own actions. It is the only New button on those pages.
function PrimaryAction({ pathname }: { pathname: string }) {
  const params = useSearchParams();
  const adsView = pathname === "/campaigns" && params.get("view") === "ads";
  const primary: { label: string; href: string } | null =
    pathname.startsWith("/articles")
      ? { label: "New article", href: "/articles?new=1" }
      : pathname.startsWith("/ads/campaigns") || adsView
        ? { label: "New ad campaign", href: "/ads/campaigns/new" }
        : pathname === "/campaigns" || pathname.startsWith("/campaigns/")
          ? { label: "New campaign", href: "/campaigns?new=1" }
          : null;
  if (!primary) return null;
  return (
    <Link
      className="bg-foreground text-background focus-ring inline-flex h-9 shrink-0 items-center whitespace-nowrap rounded-full px-4 text-sm font-medium transition-opacity hover:opacity-85"
      href={primary.href}
      aria-label={primary.label}
    >
      <span className="sm:hidden">New</span>
      <span className="hidden sm:inline">{primary.label}</span>
    </Link>
  );
}
