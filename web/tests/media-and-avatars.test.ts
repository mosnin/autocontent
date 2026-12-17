// Uploaded media is served so it cannot run as a page on this origin, and
// avatars are drawn here rather than fetched from a host the manifest and the
// security policy never named.
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { test } from "node:test";

import { MEDIA_FILE_CSP, mediaFileHeaders } from "@/lib/media-file-headers";
import { seedAvatar } from "@/lib/seed-avatar";

const root = process.cwd();

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "node_modules" && name !== ".next" && name !== "jiggicons") walk(p, out);
    } else if (/\.(tsx?|css)$/.test(name) && !/\.test\./.test(name)) out.push(p);
  }
  return out;
}

test("an uploaded SVG is an attachment that cannot run script", () => {
  const h = mediaFileHeaders("hero", "svg");
  assert.ok(h);
  assert.equal(h["content-type"], "image/svg+xml");
  assert.equal(h["content-disposition"], 'attachment; filename="hero.svg"');
  assert.equal(h["content-security-policy"], MEDIA_FILE_CSP);
  assert.match(MEDIA_FILE_CSP, /default-src 'none'/);
  assert.match(MEDIA_FILE_CSP, /\bsandbox\b/);
  assert.equal(h["x-content-type-options"], "nosniff");
});

test("raster uploads keep their type, under the same policy, inline", () => {
  for (const [ext, type] of [["png", "image/png"], ["jpg", "image/jpeg"], ["webp", "image/webp"], ["gif", "image/gif"]]) {
    const h = mediaFileHeaders("hero", ext);
    assert.ok(h);
    assert.equal(h["content-type"], type);
    assert.equal(h["content-security-policy"], MEDIA_FILE_CSP);
    assert.equal(h["content-disposition"], undefined);
  }
  // A type the upload route never stores is not served at all, whatever the
  // manifest says.
  assert.equal(mediaFileHeaders("hero", "html"), null);
});

test("the media file route serves with those headers, not the stored type", () => {
  const route = readFileSync(join(root, "app/api/media/file/[id]/route.ts"), "utf8");
  assert.match(route, /mediaFileHeaders\(id, entry\.ext\)/);
  assert.doesNotMatch(route, /entry\.type/);
});

test("an avatar is drawn locally from its seed", () => {
  const a = seedAvatar("6f1c0d1e-0000-4000-8000-000000000001");
  assert.match(a, /^data:image\/svg\+xml,/);
  assert.equal(a, seedAvatar("6f1c0d1e-0000-4000-8000-000000000001"));
  assert.notEqual(a, seedAvatar("6f1c0d1e-0000-4000-8000-000000000002"));
  assert.doesNotMatch(decodeURIComponent(a), /https?:\/\/(?!www\.w3\.org\/2000\/svg)/);
});

test("no avatar or image is fetched from a third-party avatar service", () => {
  const banned = /api\.dicebear\.com|ui-avatars\.com|gravatar\.com|boringavatars\.com|robohash\.org/;
  const hits = ["app", "components", "hooks", "lib", "marketing"]
    .flatMap((d) => walk(join(root, d)))
    .filter((p) => banned.test(readFileSync(p, "utf8")))
    .map((p) => relative(root, p));
  assert.deepEqual(hits, []);
});
