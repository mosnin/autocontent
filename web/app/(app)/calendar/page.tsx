import { api } from "@/lib/api";
import { calendarKey, DEFAULT_CALENDAR_RANGE } from "@/components/calendar/types";
import type { CalendarItem } from "@/components/calendar/types";
import { ViewLinks } from "@/components/square/view-links";
import type { Niche } from "@/lib/types";
import { QueueView } from "../queue/QueueView";
import { ScheduledView } from "../scheduled/ScheduledView";
import { CalendarClient } from "./CalendarClient";

export const dynamic = "force-dynamic";

// One schedule, three views of it: what is going out (the calendar), the
// videos being made (the queue), and the posts you wrote and scheduled.
// /queue and /scheduled redirect here (next.config.js).
const VIEWS = [
  { label: "Calendar" },
  { value: "queue", label: "Queue" },
  { value: "posts", label: "Scheduled posts" },
];

export default async function Calendar({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { view } = await searchParams;
  const current = view === "queue" || view === "posts" ? view : undefined;

  return (
    <div className="space-y-6">
      <ViewLinks base="/calendar" current={current} label="Calendar views" views={VIEWS} />
      {current === "queue" ? (
        <QueueView />
      ) : current === "posts" ? (
        <ScheduledView />
      ) : (
        <CalendarView />
      )}
    </div>
  );
}

async function CalendarView() {
  // Fetch the default window (next 30 days) server-side so the agenda
  // paints immediately; the client hands this to SWR as fallbackData
  // under the matching key.
  const [items, niches] = await Promise.all([
    api<CalendarItem[]>(calendarKey(DEFAULT_CALENDAR_RANGE)),
    api<Niche[]>("/api/v1/niches"),
  ]);
  // Real niche_id -> title lookup for the table's "Niche" column -
  // calendar items only carry niche_id, so we resolve titles once
  // server-side (same technique as the queue view).
  const nicheTitles = Object.fromEntries(niches.map((n) => [n.id, n.title]));

  return <CalendarClient initial={items} nicheTitles={nicheTitles} />;
}
