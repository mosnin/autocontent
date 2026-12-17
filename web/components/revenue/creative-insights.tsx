import { Textarea } from "@/components/ui/textarea";
import { booked, caption, interval, reason, retestBrief, testPair, type Cohort } from "@/lib/creative-insights";
import { formatMinor } from "@/lib/revenue-client";

const segments = [
  ["won", "Won"], ["qualified", "Qualified"], ["late", "Late"], ["pending", "Pending"],
  ["disqualified", "Disqualified"], ["unreviewed", "Unreviewed"],
];

export function CreativeInsights({ report }: { report: Cohort }) {
  if (!report.comparison || !report.policy || !report.variants.length) return null;
  const pair = testPair(report);
  const brief = retestBrief(report);
  const days = report.followup_days;
  return (
    <section aria-label="Creative evidence" className="min-w-0 space-y-3 border-t pt-4">
      <div className="space-y-1">
        <h3 className="text-sm font-medium">Creative evidence</h3>
        <p className="text-xs text-muted-foreground">
          Signed bookings follow the {report.policy.attribution === "first_eligible_touch" ? "first" : "last"} eligible
          touch within {report.policy.window_days} days of closing. Comparisons use the first {days} days after each
          buyer&apos;s first response to a version.
        </p>
      </div>
      {pair && brief ? <div className="space-y-2 rounded-lg border p-3 text-sm">
        <p className="break-words font-medium">Retest {caption(pair.contender)}</p>
        <p className="break-words text-muted-foreground">
          {formatMinor(pair.contender.per_buyer_cents)} per buyer against {formatMinor(pair.control.per_buyer_cents)} for {caption(pair.control)}.
          The win rate ranges did not overlap. A controlled test can check whether the creative caused the difference.
        </p>
        <details>
          <summary className="cursor-pointer text-xs font-medium">Prepare test brief</summary>
          <Textarea aria-label="Test brief" className="mt-2 w-full rounded-md border bg-background p-2 text-xs"
            rows={10} readOnly value={brief} onFocus={e => e.target.select()} />
        </details>
      </div> : <p className="text-sm" role="status">No retest suggested. {reason[report.comparison.status] ?? "Refresh the evidence."}</p>}
      <div className="divide-y rounded-lg border">
        {report.variants.map(v => (
          <details key={v.reference} className="min-w-0 p-3 text-xs">
            <summary className="cursor-pointer">
              <span className="break-words text-sm font-medium">{caption(v)}</span>
              <span className="mt-1 block text-muted-foreground tabular-nums">
                {v.buyers} buyers · {v.early_won_buyers} won in {days} days · {v.per_buyer_cents == null ?
                  "No comparable value" : formatMinor(v.per_buyer_cents) + " per buyer"}
              </span>
            </summary>
            <dl className="mt-3 grid grid-cols-2 gap-3 border-y py-3 tabular-nums sm:grid-cols-3">
              {segments.map(([key, title]) => <div key={key}>
                <dt className="text-muted-foreground">{title}</dt>
                <dd className="text-sm font-medium">{v.segments[key]}</dd>
              </div>)}
            </dl>
            <p className="mt-2 text-muted-foreground">Each buyer appears once in their strongest current group for this version.</p>
            <dl className="mt-3 space-y-1">
              <div className="flex flex-wrap justify-between gap-1"><dt>Current signed bookings</dt><dd>{booked(v)}</dd></div>
              <div className="flex flex-wrap justify-between gap-1"><dt>USD booked in {days} days</dt><dd>{formatMinor(v.early_usd_cents)}</dd></div>
              <div className="flex flex-wrap justify-between gap-1"><dt>95% win rate interval</dt><dd>{interval(v)}</dd></div>
            </dl>
            <p className="mt-2 text-muted-foreground">{reason[v.gate] ?? "Comparison unavailable"}</p>
            {v.experiment && v.recurring[0] && <div className="mt-3 border-t pt-3">
              <p className="font-medium">{v.recurring[0].buyers} buyers raised {v.recurring[0].objection} concerns.</p>
              <p className="mt-1">{v.experiment}</p>
            </div>}
          </details>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">Comparisons need full tracking, separate buyer groups, at least 30 buyers,
        at least {report.policy.minimum_won_buyers} with wins and three without per version, and sufficiently narrow win rate intervals.
        No budget changes are made.</p>
    </section>
  );
}
