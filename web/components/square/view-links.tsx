import Link from "next/link";

import { cn } from "@/lib/utils";

export interface ViewLink {
  /** The `view` search param; omitted for the place's default view. */
  value?: string;
  label: string;
}

/**
 * The views of one place, as links (each view is its own address, so a view
 * can be bookmarked and the back button works). Drawn like the Tabs
 * primitive in components/ui/tabs.tsx so a view switch looks the same
 * everywhere.
 */
export function ViewLinks({
  base,
  views,
  current,
  label,
}: {
  base: string;
  views: ViewLink[];
  current?: string;
  label: string;
}) {
  return (
    <nav
      aria-label={label}
      className="inline-flex h-10 items-center justify-center rounded-md bg-muted p-1 text-muted-foreground"
    >
      {views.map((v) => {
        const active = (v.value ?? undefined) === (current ?? undefined);
        return (
          <Link
            aria-current={active ? "page" : undefined}
            className={cn(
              "focus-ring inline-flex items-center justify-center whitespace-nowrap rounded-sm px-3 py-1.5 text-sm font-medium transition-all",
              active && "bg-background text-foreground shadow-sm",
            )}
            href={v.value ? `${base}?view=${v.value}` : base}
            key={v.value ?? "default"}
          >
            {v.label}
          </Link>
        );
      })}
    </nav>
  );
}
