import assert from "node:assert/strict";
import { test } from "node:test";
import { backendOrigin } from "../lib/backend-origin";
import { admetosConfig } from "../lib/admetos/config";
import config from "../next.config";

test("MCP and sign-in target the configured backend even without a public variable", async () => {
  const saved = process.env;
  process.env = { ...saved, NEXT_PUBLIC_API_BASE_URL: "", MARKETER_API_BASE_URL: "https://api.marketer.test/" };
  try {
    const api = backendOrigin();
    assert.equal(api, "https://api.marketer.test");
    const auth = admetosConfig({ ...process.env, ADMETOS_ISSUER: "https://accounts.example",
      ADMETOS_CLIENT_ID: "test", ADMETOS_CLIENT_SECRET: "fixture" });
    assert.equal(auth?.apiBase, api);
    assert.ok(config.rewrites);
    const rules = await config.rewrites();
    assert.ok(Array.isArray(rules));
    assert.ok(rules.some(r => r.source === "/api/mcp" && r.destination === api + "/api/mcp"));
    assert.ok(!JSON.stringify(config.env).includes("api.marketer.test"));
    assert.equal(backendOrigin({ ...process.env, NEXT_PUBLIC_API_BASE_URL: "http://localhost:8000/" }), "http://localhost:8000");
  } finally {
    process.env = saved;
  }
});

test("unsafe or credential-bearing service addresses are rejected", () => {
  for (const value of ["http://api.marketer.test", "https://someone@api.example", "https://api.example/path",
    "https://api.example?x=1", "https://api.example#frag", "not a URL"]) {
    assert.throws(() => backendOrigin({ MARKETER_API_BASE_URL: value }));
  }
  assert.equal(backendOrigin({}), "");
});

test("managed Admetos deployments cannot fall back to Clerk or split the API origin", () => {
  const env = {
    ADMETOS_REQUIRED: "true",
    ADMETOS_ISSUER: "https://accounts.example",
    ADMETOS_CLIENT_ID: "local-test",
    ADMETOS_CLIENT_SECRET: "fixture",
    MARKETER_API_BASE_URL: "https://api.marketer.test",
  };
  assert.equal(admetosConfig(env)?.apiBase, env.MARKETER_API_BASE_URL);
  for (const override of [
    { ADMETOS_ISSUER: "http://accounts.example" },
    { ADMETOS_ISSUER: "bad" },
    { ADMETOS_CLIENT_ID: "" },
    { ADMETOS_CLIENT_SECRET: " " },
    { ADMETOS_REQUIRED: "maybe" },
    { MARKETER_API_BASE_URL: "" },
    { NEXT_PUBLIC_API_BASE_URL: "https://other.marketer.test" },
  ]) assert.throws(() => admetosConfig({ ...env, ...override }));
  assert.equal(admetosConfig({ ADMETOS_REQUIRED: "false" }), null);
});
