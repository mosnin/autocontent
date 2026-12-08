"use client";

// Square UI "marketing-dashboard" template campaigns-table, ported
// verbatim - TanStack table wiring, sortable headers, row selection,
// toolbar (search + filter), and the full pagination footer. Adaptations
// are real-data mapping only:
//   - mock `campaigns` become the `campaigns` prop (our real Campaign
//     type); columns map to real fields: name, status, budget, ends,
//     objective. Template columns with no real counterpart (platforms,
//     pay rate, creators, submissions, paid, percentage) are dropped
//     rather than faked.
//   - statuses are ours (draft/running/paused/completed) rendered with the
//     template's exact badge palette (Draft/Live/Paused/Ended slots);
//   - the template's zustand store becomes local state (same behavior);
//   - the platform "Sort" dropdown is dropped (no platform field on
//     Campaign);
//   - campaign names link to the real campaign detail page and the
//     New-campaign button triggers the page's real create form.
// The body is grouped by status: each group has a sticky 36px header with a
// fold chevron and a count, and rows are 40px. That grouped-list grammar is
// adapted from yoji (Apache-2.0; see THIRD_PARTY_NOTICES.md).

import { Fragment, useMemo, useState } from "react";
import Link from "next/link";
import {
  ColumnDef,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  SortingState,
  useReactTable,
} from "@tanstack/react-table";
import { Add, ChevronDoubleLeft, ChevronDoubleRight, ChevronDown, ChevronLeft, ChevronRight, ChevronUpDown, Filter, Search } from "@/components/jiggicons";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import {
  Avatar,
  AvatarFallback,
  AvatarImage,
} from "@/components/ui/avatar";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuCheckboxItem,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";
import type { Campaign, CampaignStatus } from "@/lib/types";

// Groups in working order: what is running first, what is finished last.
const STATUS_ORDER: CampaignStatus[] = ["running", "paused", "draft", "completed"];

const STATUS_LABEL: Record<CampaignStatus, string> = {
  draft: "Draft",
  running: "Running",
  paused: "Paused",
  completed: "Completed",
};

function StatusBadge({ status }: { status: CampaignStatus }) {
  // Template palette: Draft / Live / Paused / Ended slots mapped onto our
  // real statuses.
  const variants: Record<CampaignStatus, string> = {
    draft: "border text-muted-foreground bg-transparent",
    running:
      "bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-400 border-emerald-200 dark:border-emerald-900",
    paused:
      "bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-400 border-amber-200 dark:border-amber-900",
    completed:
      "bg-pink-100 text-pink-700 dark:bg-pink-950 dark:text-pink-400 border-pink-200 dark:border-pink-900",
  };
  return (
    <Badge
      variant="outline"
      className={cn("text-xs font-medium px-2 py-0.5", variants[status])}
    >
      {STATUS_LABEL[status]}
    </Badge>
  );
}

export function CampaignsTable({
  campaigns,
  onNewCampaign,
}: {
  campaigns: Campaign[];
  /** Real action for the toolbar's New-campaign button. */
  onNewCampaign?: () => void;
}) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const [rowSelection, setRowSelection] = useState({});
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<CampaignStatus | "all">(
    "all"
  );
  const [folded, setFolded] = useState<Partial<Record<CampaignStatus, boolean>>>({});

  const columns = useMemo<ColumnDef<Campaign>[]>(
    () => [
      {
        id: "select",
        header: ({ table }) => (
          <Checkbox
            checked={
              table.getIsAllPageRowsSelected() ||
              (table.getIsSomePageRowsSelected() && "indeterminate")
            }
            onCheckedChange={(d) => table.toggleAllPageRowsSelected(d.checked === true)}
            aria-label="Select all"
          />
        ),
        cell: ({ row }) => (
          <Checkbox
            checked={row.getIsSelected()}
            onCheckedChange={(d) => row.toggleSelected(d.checked === true)}
            aria-label="Select row"
          />
        ),
        enableSorting: false,
        enableHiding: false,
      },
      {
        accessorKey: "name",
        header: ({ column }) => (
          <Button variant="ghost" className="h-auto p-0 font-medium text-xs hover:bg-transparent" onClick={() => column.toggleSorting(column.getIsSorted() === "asc")}>
            Campaign name <ChevronUpDown className="ml-1 size-3" />
          </Button>
        ),
        cell: ({ row }) => (
          <div className="flex min-w-0 max-w-52 items-center gap-2 sm:max-w-96">
            <Avatar className="size-6 shrink-0">
              <AvatarImage src={`https://api.dicebear.com/9.x/glass/svg?seed=${row.original.id}`} />
              <AvatarFallback className="text-xs">{row.original.name[0]}</AvatarFallback>
            </Avatar>
            <Link
              href={`/campaigns/${row.original.id}`}
              className="text-sm font-medium truncate hover:underline"
            >
              {row.original.name}
            </Link>
          </div>
        ),
      },
      {
        accessorKey: "status",
        header: ({ column }) => (
          <Button variant="ghost" className="h-auto p-0 font-medium text-xs hover:bg-transparent" onClick={() => column.toggleSorting(column.getIsSorted() === "asc")}>
            Status <ChevronUpDown className="ml-1 size-3" />
          </Button>
        ),
        cell: ({ row }) => <StatusBadge status={row.original.status} />,
      },
      {
        accessorKey: "budget_usd",
        header: ({ column }) => (
          <Button variant="ghost" className="h-auto p-0 font-medium text-xs hover:bg-transparent" onClick={() => column.toggleSorting(column.getIsSorted() === "asc")}>
            Budget <ChevronUpDown className="ml-1 size-3" />
          </Button>
        ),
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">
            {`$${Number(row.original.budget_usd).toLocaleString()}`}
          </span>
        ),
      },
      {
        accessorKey: "ends_at",
        header: ({ column }) => (
          <Button variant="ghost" className="h-auto p-0 font-medium text-xs hover:bg-transparent" onClick={() => column.toggleSorting(column.getIsSorted() === "asc")}>
            Ends <ChevronUpDown className="ml-1 size-3" />
          </Button>
        ),
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">
            {row.original.ends_at
              ? new Date(row.original.ends_at).toLocaleDateString()
              : "-"}
          </span>
        ),
      },
      {
        accessorKey: "objective",
        header: ({ column }) => (
          <Button variant="ghost" className="h-auto p-0 font-medium text-xs hover:bg-transparent" onClick={() => column.toggleSorting(column.getIsSorted() === "asc")}>
            Objective <ChevronUpDown className="ml-1 size-3" />
          </Button>
        ),
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground max-w-70 truncate inline-block align-middle">
            {row.original.objective || "-"}
          </span>
        ),
      },
    ],
    []
  );

  const filteredData = useMemo(() => {
    let result = campaigns;
    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase();
      result = result.filter((c) => c.name.toLowerCase().includes(q));
    }
    if (statusFilter !== "all") {
      result = result.filter((c) => c.status === statusFilter);
    }
    return result;
  }, [campaigns, searchQuery, statusFilter]);

  const table = useReactTable({
    data: filteredData,
    columns,
    state: { sorting, rowSelection },
    onSortingChange: setSorting,
    onRowSelectionChange: setRowSelection,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    initialState: { pagination: { pageSize: 8 } },
  });

  const hasActiveFilters = statusFilter !== "all";
  const pageSize = table.getState().pagination.pageSize;
  const pageIndex = table.getState().pagination.pageIndex;
  const totalRows = filteredData.length;
  const from = totalRows === 0 ? 0 : pageIndex * pageSize + 1;
  const to = Math.min((pageIndex + 1) * pageSize, totalRows);

  return (
    <div className="flex min-w-0 flex-col rounded-lg border bg-card">
      <div className="flex items-center gap-2 border-b p-4 sm:gap-3">
        <div className="relative min-w-0 flex-1 sm:max-w-xs">
          <Search animate="none" className="absolute left-3 top-1/2 -translate-y-1/2 size-3.5 text-muted-foreground" />
          <Input
            placeholder="Search campaigns..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="pl-9 h-8 text-sm"
          />
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" className="h-8 gap-1.5 text-xs">
                <Filter className="size-3" />
                Filter
                {hasActiveFilters && <span className="text-muted-foreground tabular-nums">1</span>}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="w-48">
              <DropdownMenuCheckboxItem checked={statusFilter === "all"} onCheckedChange={() => setStatusFilter("all")}>
                All statuses
              </DropdownMenuCheckboxItem>
              <DropdownMenuCheckboxItem checked={statusFilter === "draft"} onCheckedChange={() => setStatusFilter("draft")}>
                Draft
              </DropdownMenuCheckboxItem>
              <DropdownMenuCheckboxItem checked={statusFilter === "running"} onCheckedChange={() => setStatusFilter("running")}>
                Running
              </DropdownMenuCheckboxItem>
              <DropdownMenuCheckboxItem checked={statusFilter === "paused"} onCheckedChange={() => setStatusFilter("paused")}>
                Paused
              </DropdownMenuCheckboxItem>
              <DropdownMenuCheckboxItem checked={statusFilter === "completed"} onCheckedChange={() => setStatusFilter("completed")}>
                Completed
              </DropdownMenuCheckboxItem>
              {statusFilter !== "all" && (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onClick={() => setStatusFilter("all")}>Clear filter</DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
        <Button size="sm" className="ml-auto h-8 shrink-0 gap-1.5" onClick={onNewCampaign} aria-label="New campaign">
          <Add className="size-3.5" />
          <span className="hidden sm:inline">New campaign</span>
        </Button>
      </div>

      <div className="app-grouped-table overflow-x-auto xl:overflow-visible">
        <Table>
          <TableHeader>
            {table.getHeaderGroups().map((headerGroup) => (
              <TableRow key={headerGroup.id} className="hover:bg-transparent">
                {headerGroup.headers.map((header) => (
                  <TableHead key={header.id} className="text-xs font-medium text-muted-foreground h-10 whitespace-nowrap">
                    {header.isPlaceholder ? null : flexRender(header.column.columnDef.header, header.getContext())}
                  </TableHead>
                ))}
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {table.getRowModel().rows.length ? (
              STATUS_ORDER.map((status) => {
                const rows = table.getRowModel().rows.filter((r) => r.original.status === status);
                if (rows.length === 0) return null;
                const open = !folded[status];
                return (
                  <Fragment key={status}>
                    <TableRow>
                      <TableCell colSpan={columns.length} className="sticky top-0 z-5">
                        <div className="app-group-head">
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-expanded={open}
                            onClick={() => setFolded((f) => ({ ...f, [status]: open }))}
                          >
                            <ChevronDown aria-hidden />
                            {STATUS_LABEL[status]}
                            <span className="app-group-count">{rows.length}</span>
                          </Button>
                          {status === "draft" && onNewCampaign ? (
                            <span className="app-group-actions">
                              <Button variant="ghost" size="sm" onClick={onNewCampaign}>
                                New campaign
                              </Button>
                            </span>
                          ) : null}
                        </div>
                      </TableCell>
                    </TableRow>
                    {open &&
                      rows.map((row) => (
                        <TableRow key={row.id} className="app-row-hover h-10 border-b last:border-0" data-state={row.getIsSelected() && "selected"}>
                          {row.getVisibleCells().map((cell) => (
                            <TableCell key={cell.id} className="py-2 whitespace-nowrap">
                              {flexRender(cell.column.columnDef.cell, cell.getContext())}
                            </TableCell>
                          ))}
                        </TableRow>
                      ))}
                  </Fragment>
                );
              })
            ) : (
              <TableRow>
                <TableCell colSpan={columns.length} className="h-24 text-center text-muted-foreground">
                  No campaigns found.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>

      <div className="flex flex-col sm:flex-row items-center justify-between gap-4 px-4 py-3 border-t">
        <div className="flex items-center gap-4 text-sm text-muted-foreground">
          <span>
            {totalRows === 0
              ? "0 campaigns"
              : `Showing ${from} to ${to} of ${totalRows} campaigns`}
          </span>
          <div className="flex items-center gap-2">
            <span className="hidden sm:inline">Rows per page</span>
            <Select value={String(pageSize)} onValueChange={(v) => table.setPageSize(Number(v))}>
              <SelectTrigger className="h-8 w-17.5">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="5">5</SelectItem>
                <SelectItem value="8">8</SelectItem>
                <SelectItem value="10">10</SelectItem>
                <SelectItem value="20">20</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <Button variant="outline" size="icon" className="size-8" onClick={() => table.setPageIndex(0)} disabled={!table.getCanPreviousPage()}>
            <ChevronDoubleLeft className="size-4" />
          </Button>
          <Button variant="outline" size="icon" className="size-8" onClick={() => table.previousPage()} disabled={!table.getCanPreviousPage()}>
            <ChevronLeft className="size-4" />
          </Button>
          <span className="px-2 text-sm tabular-nums">
            {pageIndex + 1} / {table.getPageCount() || 1}
          </span>
          <Button variant="outline" size="icon" className="size-8" onClick={() => table.nextPage()} disabled={!table.getCanNextPage()}>
            <ChevronRight className="size-4" />
          </Button>
          <Button variant="outline" size="icon" className="size-8" onClick={() => table.setPageIndex(table.getPageCount() - 1)} disabled={!table.getCanNextPage()}>
            <ChevronDoubleRight className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  );
}
