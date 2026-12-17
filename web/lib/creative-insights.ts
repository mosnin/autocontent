import { formatMinor } from "@/lib/revenue-client";

export type CreativeVersion = {
  reference: string; label: string; responses: number; qualified: number; late: number;
  maturing: number; objections: number; disqualified: number;
  buyers: number; segments: Record<string, number>; booked_minor: Record<string, number>;
  early_won_buyers: number; early_usd_cents: number; per_buyer_cents: number | null;
  gate: string; rate_low: number | null; rate_high: number | null;
  recurring: { buyers: number; objection: string }[]; experiment: string | null;
};
export type Comparison = { status: string; reference?: string; control?: string; eligible_versions?: number };
export type Cohort = {
  campaign_id: string; start: string; end_exclusive: string; spend_cents: number; spend_days: number;
  cost_per_qualified_cents: number | null; qualified: number; status: string; followup_days: number;
  recurring: { buyers: number; objection: string }[]; variants: CreativeVersion[];
  claim_reviews?: { id: string; reference: string; criterion: string; environment: string;
    failed_build: string; failed_at: string; verified_build: string | null; verified_at: string | null; affected_deals: number }[];
  comparison?: Comparison;
  policy?: { attribution: string; window_days: number; minimum_won_buyers: number };
};

export const reason: Record<string, string> = {
  claim_review: "A product claim failed verification. Review the repair before using this version.",
  incomplete_spend: "Reconcile campaign spend before comparing versions.",
  insufficient_evidence: "At least two versions need enough independent buyer evidence.",
  tied_value: "Booked revenue per buyer is tied.",
  uncertain_rates: "Revenue and win rates do not establish a clear lead.",
  shared_buyers: "Some buyers appear in multiple versions.",
  partial_tracking: "Tracking began after the cohort started.",
  multiple_currencies: "Bookings include another currency. No exchange rate was assumed.",
  policy_minimum: "The workspace requires more distinct won buyers.",
  insufficient_sample: "At least 30 distinct buyers are needed.",
  insufficient_outcomes: "At least three buyers with wins and three without wins are needed.",
  too_uncertain: "The range of plausible win rates is too wide.",
  eligible: "Eligible for comparison",
};

export function caption(version: CreativeVersion) {
  return version.label + " · " + version.reference.slice(0, 8);
}

export function interval(version: CreativeVersion) {
  const { rate_low: low, rate_high: high } = version;
  if (low == null || high == null) return "Unavailable";
  return (100 * low).toFixed(1) + "% to " + (100 * high).toFixed(1) + "%";
}

export function booked(version: CreativeVersion) {
  return Object.entries(version.booked_minor).map(([code, amount]) => formatMinor(amount, code)).join(" + ")
    || "No credited wins";
}

export function testPair(report: Cohort) {
  const c = report.comparison;
  if (c?.status !== "retest" || report.spend_days !== 30 || report.spend_cents < 0) return null;
  const contender = report.variants.find(v => v.reference === c.reference);
  const control = report.variants.find(v => v.reference === c.control);
  if (!contender || !control || contender === control || [contender, control].some(v =>
    v.gate !== "eligible" || v.per_buyer_cents == null || v.buyers < 30 ||
    v.early_won_buyers < (report.policy?.minimum_won_buyers ?? 3))) return null;
  if (contender.rate_low == null || control.rate_high == null || contender.rate_low <= control.rate_high ||
      contender.early_usd_cents * control.buyers <= control.early_usd_cents * contender.buyers) return null;
  return { contender, control };
}

export function retestBrief(report: Cohort) {
  const pair = testPair(report);
  if (!pair) return null;
  const describe = (v: CreativeVersion) => caption(v) + " (" + v.reference + ") · " +
    v.early_won_buyers + " of " + v.buyers + " buyers won · " + formatMinor(v.per_buyer_cents) + " per buyer";
  return [
    "Creative retest for campaign " + report.campaign_id,
    "Cohort from " + report.start.slice(0, 10) + " until " + report.end_exclusive.slice(0, 10) + " UTC, exclusive.",
    "Candidate · " + describe(pair.contender), "Control · " + describe(pair.control),
    "Randomly split the same eligible audience. Keep placement, offer, timing and budget fixed. Vary only the creative.",
    "Predefine the sample size and decision rule. Compare signed USD bookings per responding buyer and win rate within " +
      report.followup_days + " days of first response. Also check delivery cost and total bookings per impression.",
    "The observed difference does not establish causality. No spend or publishing is authorized.",
  ].join("\n");
}
