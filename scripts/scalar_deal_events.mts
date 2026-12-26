// Prints the deal events Scalar's own publisher builds, as JSON, so
// Marketer's tests can pin the shape it consumes to the real thing.
//
//   SCALAR_REPO=../Sicarii npx tsx scripts/scalar_deal_events.mts
//
// Fixed inputs, so the output is byte-stable: tests/fixtures/scalar/
// deal_events.json is this script's output, and tests/test_scalar_contract.py
// regenerates and compares it whenever a Scalar checkout is present.
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const repo = resolve(process.env.SCALAR_REPO ?? "../Sicarii");
const objects = await import(pathToFileURL(resolve(repo, "src/lib/admetos/objects.ts")).href);

const at = new Date("2026-11-20T10:00:00.000Z");
const contact = {
  id: "cnt_ada",
  name: "Ada Lovelace",
  email: "ada@example.com",
  company: "Analytical",
  entity: { id: "ent_analytical", name: "Analytical Engines" },
};
const deal = (id: string, stage: "WON" | "LOST", amount: number | null, currency: string | null) =>
  objects.buildEnvelope({
    name: stage === "WON" ? "deal.won" : "deal.lost",
    kind: "deal",
    recordId: id,
    at,
    orgId: "org_acme",
    data: objects.dealEventData({ id, stage, amount, currency, pipeline: { name: "Enterprise" }, contact }),
  });

const revision = (reopened: boolean) => {
  const changed = new Date(at.getTime() + (reopened ? 2 : 1) * 86_400_000);
  return objects.buildEnvelope({
    name: reopened ? "deal.reopened" : "deal.corrected",
    kind: "deal", recordId: "deal_1", at: changed, orgId: "org_acme",
    data: {
      ...objects.dealEventData({
        id: "deal_1", stage: reopened ? "ENGAGING" : "WON",
        amount: reopened ? null : 750000, currency: reopened ? null : "USD",
        pipeline: { name: "Enterprise" }, contact,
      }),
      revision: changed.getTime(),
      closedAt: reopened ? null : at.toISOString(),
    },
  });
};

process.stdout.write(
  JSON.stringify(
    {
      won: deal("deal_1", "WON", 1250000, "USD"),
      won_without_amount: deal("deal_2", "WON", null, null),
      corrected: revision(false),
      reopened: revision(true),
      lost: deal("deal_3", "LOST", 90000, "EUR"),
      won_in_yen: deal("deal_4", "WON", 150000, "JPY"),
    },
    null,
    2,
  ) + "\n",
);
