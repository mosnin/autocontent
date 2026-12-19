import assert from "node:assert/strict";
import { test } from "node:test";
import { booked, interval, retestBrief, testPair, type Cohort, type CreativeVersion } from "@/lib/creative-insights";

const a: CreativeVersion = {
  reference: "aaaaaaa1", label: "Original", responses: 100, qualified: 70, late: 0,
  maturing: 0, disqualified: 0, objections: 0, buyers: 100, segments: { won: 40 },
  booked_minor: { USD: 400000 }, early_won_buyers: 40, early_usd_cents: 400000,
  per_buyer_cents: 4000, gate: "eligible", rate_low: 0.31, rate_high: 0.5,
  recurring: [], experiment: null,
};
const b: CreativeVersion = { ...a, label: "Control", reference: "bbbbbbb2", early_usd_cents: 100000,
  booked_minor: { USD: 100000 }, early_won_buyers: 10, per_buyer_cents: 1000, rate_low: 0.06, rate_high: 0.17 };
const report: Cohort = {
  campaign_id: "demo", start: "2026-06-01", end_exclusive: "2026-07-01", spend_cents: 30000,
  spend_days: 30, qualified: 90, status: "Measured", followup_days: 7,
  cost_per_qualified_cents: 333, recurring: [], variants: [a, b],
  comparison: { status: "retest", reference: a.reference, control: b.reference },
  policy: { attribution: "last_eligible_touch", window_days: 30, minimum_won_buyers: 3 },
};

test("brief names the cohort, candidate and control", () => {
  assert.equal(testPair(report)?.contender, a);
  const brief = retestBrief(report)!;
  assert.match(brief, /40 of 100 buyers won/);
  assert.match(brief, /Original/);
  assert.match(brief, /Control/);
  assert.match(brief, /2026-06-01/);
  assert.match(brief, /No spend or publishing is authorized/);
});

test("reports currencies separately and preserves unknowns", () => {
  assert.equal(booked({ ...a, booked_minor: { USD: 1300, EUR: 9700 } }), "$13 + €97");
  assert.equal(booked({ ...a, booked_minor: {} }), "No credited wins");
  assert.equal(interval(a), "31.0% to 50.0%");
  assert.equal(interval({ ...a, rate_low: null }), "Unavailable");
});

for (const [name, change] of Object.entries<Partial<Cohort>>({
  "recommendation withdrawn": { comparison: { status: "insufficient_evidence" } },
  "missing comparison": { comparison: undefined },
  "duplicate candidate": { comparison: { status: "retest", reference: a.reference, control: a.reference } },
  "missing control": { variants: [a] },
  "incomplete spend": { spend_days: 29 },
  "negative spend": { spend_cents: -1 },
  "insufficient buyers": { variants: [a, { ...b, buyers: 29 }] },
  "partial tracking": { variants: [{ ...a, gate: "partial_tracking" }, b] },
  "currency uncertainty": { variants: [{ ...a, per_buyer_cents: null }, b] },
  "higher policy threshold": { policy: { ...report.policy!, minimum_won_buyers: 11 } },
  "overlapping ranges": { variants: [a, { ...b, rate_high: 0.32 }] },
  "contradictory revenue": { variants: [{ ...a, early_usd_cents: 90000 }, b] },
})) {
  test("suppresses a test brief on " + name, () => assert.equal(retestBrief({ ...report, ...change }), null));
}
