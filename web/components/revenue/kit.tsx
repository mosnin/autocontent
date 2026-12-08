// Shared pieces for the Revenue product's pages: the same table chrome and
// tonal-badge technique as the Ads activity log, so the two products that
// talk about money read as one family. Server-safe (no hooks).

import Link from "next/link";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { PROOF_LABEL, PROOF_TONE, recordHref, type ProofStatus } from "@/lib/revenue-client";

export const TONE = {
  good: "bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-400 border-emerald-200 dark:border-emerald-900",
  wait: "bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-400 border-amber-200 dark:border-amber-900",
  bad: "bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-400 border-rose-200 dark:border-rose-900",
  quiet: "border text-muted-foreground bg-transparent",
} as const;

export function ToneBadge({ tone, children }: { tone: keyof typeof TONE; children: ReactNode }) {
  return (
    <Badge variant="outline" className={cn("text-xs font-medium px-2 py-0.5", TONE[tone])}>
      {children}
    </Badge>
  );
}

export function ProofBadge({ status }: { status: ProofStatus }) {
  return (
    <Badge variant="outline" className={cn("text-xs font-medium px-2 py-0.5", PROOF_TONE[status])}>
      {PROOF_LABEL[status]}
    </Badge>
  );
}

export function EmptyCard({
  title,
  children,
  action,
}: {
  title: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <Card>
      <CardContent className="flex flex-col items-center justify-center gap-3 py-14 text-center">
        <h3 className="text-lg font-semibold">{title}</h3>
        <div className="max-w-md text-sm text-muted-foreground">{children}</div>
        {action}
      </CardContent>
    </Card>
  );
}

export interface Column {
  label: string;
  align?: "right";
  /** Hidden below the sm breakpoint so phone rows keep the essentials. */
  wide?: boolean;
}

export function DataTable({ columns, children }: { columns: Column[]; children: ReactNode }) {
  return (
    <div className="flex flex-col rounded-lg border bg-card">
      <div className="overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              {columns.map((c) => (
                <TableHead
                  key={c.label}
                  className={cn(
                    "h-10 whitespace-nowrap text-xs font-medium text-muted-foreground",
                    c.align === "right" && "text-right",
                    c.wide && "hidden sm:table-cell",
                  )}
                >
                  {c.label}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>{children}</TableBody>
        </Table>
      </div>
    </div>
  );
}

export function Row({ children }: { children: ReactNode }) {
  return <TableRow className="border-b last:border-0 hover:bg-muted/30">{children}</TableRow>;
}

export function Cell({
  children,
  align,
  wide,
  mono,
  className,
}: {
  children: ReactNode;
  align?: "right";
  wide?: boolean;
  mono?: boolean;
  className?: string;
}) {
  return (
    <TableCell
      className={cn(
        "py-3 text-sm",
        align === "right" && "text-right",
        wide && "hidden sm:table-cell",
        mono && "font-mono tabular-nums",
        className,
      )}
    >
      {children}
    </TableCell>
  );
}

export function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link className="text-brand underline underline-offset-2" href={href}>
      {children}
    </Link>
  );
}

/**
 * A record shown by its name. Marketer's own campaigns open in the app;
 * records that live in another Admetos app open through the platform
 * resolver. The URN stays on hover for anyone who needs the id.
 */
export function RecordLink({
  urn,
  children,
  className,
}: {
  urn: string;
  children: ReactNode;
  className?: string;
}) {
  const href = recordHref(urn);
  const cls = cn("text-foreground underline decoration-muted-foreground/40 underline-offset-2 hover:decoration-current", className);
  if (!href) return <span className={className} title={urn}>{children}</span>;
  return href.startsWith("/") ? (
    <Link className={cls} href={href} title={urn}>
      {children}
    </Link>
  ) : (
    <a className={cls} href={href} title={urn}>
      {children}
    </a>
  );
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

export function LoadingRows({ rows = 5 }: { rows?: number }) {
  return (
    <div className="rounded-lg border bg-card">
      <div className="divide-y">
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="flex items-center gap-4 p-4">
            <div className="h-5 w-24 animate-pulse rounded-full bg-muted" />
            <div className="h-4 flex-1 animate-pulse rounded bg-muted" />
            <div className="ml-auto h-4 w-16 animate-pulse rounded bg-muted" />
          </div>
        ))}
      </div>
    </div>
  );
}
