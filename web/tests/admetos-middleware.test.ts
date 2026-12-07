// The middleware under Sign in with Admetos: Clerk never runs, protected
// pages need the session cookie, and the redirect keeps where you were going.
import assert from "node:assert/strict";
import { test } from "node:test";

import { NextRequest, type NextFetchEvent } from "next/server";

import middleware from "@/middleware";

const ENV = {
  ADMETOS_ISSUER: "https://accounts.admetos.test",
  ADMETOS_CLIENT_ID: "client_marketer_web",
  ADMETOS_CLIENT_SECRET: "test-client-secret-not-real",
};

function withEnv<T>(fn: () => T): T {
  const saved = { ...process.env };
  Object.assign(process.env, ENV);
  try {
    return fn();
  } finally {
    process.env = saved;
  }
}

const event = {} as NextFetchEvent;

test("a protected page without a session goes to sign-in, keeping the destination", async () => {
  const res = await withEnv(() =>
    middleware(new NextRequest("https://marketer.test/niches/42?tab=x"), event),
  );
  assert.ok(res);
  assert.equal(res.status, 307);
  const to = new URL(res.headers.get("location") ?? "");
  assert.equal(to.pathname, "/sign-in");
  assert.equal(to.searchParams.get("redirect_url"), "/niches/42?tab=x");
});

test("a session cookie lets the page through; sign-in is always reachable", async () => {
  const withCookie = new NextRequest("https://marketer.test/home", {
    headers: { cookie: "marketer_admetos_session=mks_abc" },
  });
  const ok = await withEnv(() => middleware(withCookie, event));
  assert.equal(ok?.headers.get("x-middleware-next"), "1");
  const signIn = await withEnv(() => middleware(new NextRequest("https://marketer.test/sign-in"), event));
  assert.equal(signIn?.headers.get("x-middleware-next"), "1");
});
