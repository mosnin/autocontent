"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Home } from "@/components/jiggicons";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { ThemeToggle } from "@/components/square/theme-toggle";
import { openCommandPalette } from "@/components/command-palette";
import { productForPath } from "@/lib/products";
import { PRODUCT_ICONS } from "@/components/square/sidebar";

export function SquareHeader() {
  const pathname = usePathname();
  const active = productForPath(pathname);

  const isHome = pathname === "/home";
  const Icon = isHome ? Home : PRODUCT_ICONS[active.id];

  const page = active.groups
    .flatMap((g) => g.items)
    .filter((i) => !i.soon)
    .filter((i) => pathname === i.href || pathname.startsWith(`${i.href}/`))
    .sort((a, b) => b.href.length - a.href.length)[0];
  const label = isHome ? "Home" : (page?.label ?? active.label);

  // The primary action follows the product you're standing in — a "New
  // campaign" button on the privacy page helps nobody. Revenue has none:
  // its one action (run attribution) lives on the page it changes.
  const primary: { label: string; href: string } | null =
    active.id === "studio"
      ? { label: "New video", href: "/dashboard" }
      : active.id === "press"
        ? { label: "New article", href: "/articles?new=1" }
        : active.id === "ads"
          ? { label: "New ad campaign", href: "/ads/campaigns/new" }
          : active.id === "revenue"
            ? null
            : { label: "New campaign", href: "/campaigns" };

  return (
    // The view header: one 52px row, the title and the product it sits in,
    // then the actions (app/app-shell.css).
    <header className="app-view-header w-full shrink-0">
      <div className="flex min-w-0 items-center gap-3">
        <SidebarTrigger className="-ml-2 rounded-full" />
        <div className="flex min-w-0 items-baseline gap-2">
          <Icon className="text-muted-foreground size-4 shrink-0 self-center" />
          <span className="truncate text-sm font-medium tracking-tight">{label}</span>
          {!isHome && label !== active.label ? (
            <span className="app-view-sub hidden truncate sm:inline">{active.label}</span>
          ) : null}
        </div>
      </div>

      <div className="flex items-center gap-2">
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
        {primary ? (
          <Link
            className="bg-foreground text-background focus-ring inline-flex h-9 items-center rounded-full px-4 text-sm font-medium transition-opacity hover:opacity-85"
            href={primary.href}
          >
            {primary.label}
          </Link>
        ) : null}
      </div>
    </header>
  );
}
