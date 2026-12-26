// Revenue display helpers: money in each currency's own minor unit, and
// records linked by where they live.
import assert from "node:assert/strict";
import { test } from "node:test";

import { budgetSummary, formatMinor, recordHref, type BudgetEvidence } from "@/lib/revenue-client";

test("minor units format with the currency's exponent", () => {
  assert.equal(formatMinor(1_250_000, "USD"), "$12,500");
  assert.equal(formatMinor(1_250_050, "USD"), "$12,500.50");
  assert.equal(formatMinor(150_000, "JPY"), "¥150,000");
  assert.match(formatMinor(12_345, "KWD"), /^KWD\s12\.345$/);
});

test("a deal without an amount says so instead of showing zero", () => {
  assert.equal(formatMinor(null, null), "No amount");
  assert.equal(formatMinor(100, null), "No amount");
});

test("Marketer campaigns open in the app; other apps' records through the resolver", () => {
  assert.equal(recordHref("urn:admetos:marketer:ad_campaign:abc"), "/ads/campaigns/abc");
  assert.equal(recordHref("urn:admetos:marketer:article:abc"), "/articles/abc");
  assert.equal(recordHref("urn:admetos:marketer:campaign:abc"), "/campaigns/abc");
  assert.equal(recordHref("urn:admetos:marketer:video:abc"), "/queue/abc");
  assert.equal(
    recordHref("urn:admetos:scalar:deal:deal_1"),
    "https://accounts.admetos.org/l/urn:admetos:scalar:deal:deal_1",
  );
  assert.equal(recordHref("deal-42"), null);
});

const campaign = "urn:admetos:marketer:ad_campaign:demo";
const proof: BudgetEvidence = {
  campaign_urn: campaign, status: "proven", currency: "USD",
  proven_revenue_minor: 300000, counted_outcomes: 3, spend_minor: 100000,
  spend_currency: "USD", return_on_spend: "3.00", run_id: "one",
  run_as_of: "2026-11-01T12:00:00Z", period_start: "2026-10-02T00:00:00Z",
  period_end_exclusive: "2026-11-01T00:00:00Z", touch_window_days: 7,
  needs_refresh: false, reasons: [],
};

test("approvals show booked revenue and matched spend", () => {
  assert.equal(budgetSummary(proof, campaign), "Proven · 3 deals · $3,000 booked · 3.00× spend");
});

test("stale, mismatched, legacy and missing runs show no amount", () => {
  for (const changes of [{ needs_refresh: true }, { campaign_urn: "other" }, { period_start: "" }, { run_id: null }]) {
    assert.doesNotMatch(budgetSummary({ ...proof, ...changes }, campaign), /[$×]/);
  }
});

test("no ratio with incompatible currencies, too few deals or no spend", () => {
  for (const changes of [{ currency: "EUR" }, { counted_outcomes: 0 }, { spend_minor: null },
    { spend_minor: 0 }, { status: "insufficient_evidence" as const }]) {
    assert.doesNotMatch(budgetSummary({ ...proof, ...changes }, campaign), /×/);
  }
});
