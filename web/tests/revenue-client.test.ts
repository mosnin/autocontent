// Revenue display helpers: money in each currency's own minor unit, and
// records linked by where they live.
import assert from "node:assert/strict";
import { test } from "node:test";

import { formatMinor, recordHref } from "@/lib/revenue-client";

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
