"use client";

// Adapted from the Square UI marketing dashboard. The compact view reuses
// the table rows, selection and sorting, with budgets next to each name.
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
import { ChevronDoubleLeft, ChevronDoubleRight, ChevronDown, ChevronLeft, ChevronRight, ChevronUpDown, Filter, Search } from "@/components/jiggicons";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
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
import { matchesCampaign, splitDecision } from "@/lib/orbit-reference";
import type { Campaign, CampaignStatus } from "@/lib/types";

// Groups in working order: what is running first, what is finished last.
const STATUS_ORDER: CampaignStatus[] = ["running", "paused", "draft", "completed"];

const STATUS_LABEL: Record<CampaignStatus, string> = {
  draft: "Draft",
  running: "Running",
  paused: "Paused",
  completed: "Completed",
};

const SORT_FIELDS = [
  ["name", "Campaign name"], ["status", "Status"], ["budget_usd", "Budget"],
  ["ends_at", "End date"], ["objective", "Objective"],
] as const;

export function CampaignsTable({ campaigns }: { campaigns: Campaign[] }) {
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
            aria-label={`Select ${row.original.name}`}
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
          <div className="flex min-w-0 items-center gap-2 sm:max-w-96">
            <Link
              href={`/campaigns/${row.original.id}`}
              className="min-w-0 text-sm font-medium truncate hover:underline"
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
        cell: ({ row }) => <span className="text-sm text-muted-foreground">{STATUS_LABEL[row.original.status]}</span>,
      },
      {
        accessorKey: "budget_usd",
        sortingFn: (a, b) => Number(a.original.budget_usd) - Number(b.original.budget_usd),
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
              ? <><span className="sm:hidden">Ends </span>{new Date(row.original.ends_at).toLocaleDateString()}</>
              : <span className="hidden sm:inline">–</span>}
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
        cell: ({ row }) => {
          const { objective, decision } = splitDecision(row.original.objective);
          return (
            <div className="min-w-0 text-sm text-muted-foreground sm:max-w-70">
              <span className="block truncate">{objective || <span className="hidden sm:inline">–</span>}</span>
              {decision && <span title={decision} className="block truncate font-mono text-xs">Orbit {decision.slice(0, 8)}</span>}
            </div>
          );
        },
      },
    ],
    []
  );

  const filteredData = useMemo(() => {
    let result = campaigns;
    if (searchQuery.trim()) {
      result = result.filter((c) => matchesCampaign(c.name, c.objective, searchQuery));
    }
    if (statusFilter !== "all") {
      result = result.filter((c) => c.status === statusFilter);
    }
    return result;
  }, [campaigns, searchQuery, statusFilter]);

  const table = useReactTable({
    data: filteredData,
    getRowId: (row) => row.id,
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
            placeholder="Search campaigns"
            aria-label="Search by name, objective or Orbit decision ID"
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
      </div>

      <div className="app-grouped-table app-campaigns overflow-x-auto xl:overflow-visible">
        <Table>
          <TableHeader>
            {table.getHeaderGroups().map((headerGroup) => (
              <TableRow key={headerGroup.id} className="hover:bg-transparent">
                {headerGroup.headers.map((header) => (
                  <TableHead key={header.id} data-field={header.id} className="text-xs font-medium text-muted-foreground h-10 whitespace-nowrap">
                    {header.isPlaceholder ? null : flexRender(header.column.columnDef.header, header.getContext())}
                  </TableHead>
                ))}
                <TableHead className="sm:hidden text-xs text-muted-foreground" colSpan={columns.length - 1}>
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button variant="ghost" size="sm" className="px-0 text-xs">
                        {sorting[0] ? SORT_FIELDS.find(([id]) => id === sorting[0].id)?.[1] : "Sort by"}
                        {sorting[0] ? (sorting[0].desc ? " ↓" : " ↑") : <ChevronUpDown className="size-3" />}
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="start">
                      {SORT_FIELDS.map(([id, field]) => (
                        <DropdownMenuItem key={id} onClick={() => setSorting([{ id, desc: sorting[0]?.id === id && !sorting[0].desc }])}>
                          {field}{sorting[0]?.id === id && (sorting[0].desc ? " ↓" : " ↑")}
                        </DropdownMenuItem>
                      ))}
                      <DropdownMenuSeparator />
                      <DropdownMenuItem onClick={() => setSorting([])}>Reset order</DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </TableHead>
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
                        </div>
                      </TableCell>
                    </TableRow>
                    {open &&
                      rows.map((row) => (
                        <TableRow key={row.id} className="app-row-hover h-10 border-b last:border-0" data-state={row.getIsSelected() && "selected"}>
                          {row.getVisibleCells().map((cell) => (
                            <TableCell key={cell.id} data-field={cell.column.id} className="py-2 whitespace-nowrap">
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
        <div className="flex w-full sm:w-auto items-center justify-between gap-2 sm:gap-4 text-sm text-muted-foreground">
          <span>
            {totalRows === 0
              ? "0 campaigns"
              : `${from}–${to} of ${totalRows} ${totalRows === 1 ? "campaign" : "campaigns"}`}
          </span>
          <div className="flex items-center gap-2">
            <span className="hidden sm:inline">Rows per page</span>
            <Select value={String(pageSize)} onValueChange={(v) => table.setPageSize(Number(v))}>
              <SelectTrigger aria-label="Rows per page" className="h-8 w-17.5">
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
          <Button variant="outline" size="icon" aria-label="First page" className="size-8" onClick={() => table.setPageIndex(0)} disabled={!table.getCanPreviousPage()}>
            <ChevronDoubleLeft className="size-4" />
          </Button>
          <Button variant="outline" size="icon" aria-label="Previous page" className="size-8" onClick={() => table.previousPage()} disabled={!table.getCanPreviousPage()}>
            <ChevronLeft className="size-4" />
          </Button>
          <span className="px-2 text-sm tabular-nums">
            {pageIndex + 1} / {table.getPageCount() || 1}
          </span>
          <Button variant="outline" size="icon" aria-label="Next page" className="size-8" onClick={() => table.nextPage()} disabled={!table.getCanNextPage()}>
            <ChevronRight className="size-4" />
          </Button>
          <Button variant="outline" size="icon" aria-label="Last page" className="size-8" onClick={() => table.setPageIndex(table.getPageCount() - 1)} disabled={!table.getCanNextPage()}>
            <ChevronDoubleRight className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  );
}
