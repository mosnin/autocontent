import assert from "node:assert/strict";
import { test } from "node:test";
import { matchesCampaign, splitDecision } from "../lib/orbit-reference";

const decision = "7f00d037-3dce-432d-86a0-4ce3611e5491";
test("Orbit decision references can be read and searched without changing content", () => {
  const text = `First\nSecond\n\nOrbit decision ${decision}`;
  assert.deepEqual(splitDecision(text), { objective: "First\nSecond", decision });
  assert.equal(matchesCampaign("Campaign", text, " 7F00D037 "), true);
  assert.equal(matchesCampaign("Research", undefined, " arCh "), true);
  assert.equal(matchesCampaign("Extra", undefined, "7f00d037"), false);
  for (const objective of [text + " more", "Orbit decision 0", "Story", text + "/xyz"]) {
    assert.deepEqual(splitDecision(objective), { objective, decision: null });
  }
});
