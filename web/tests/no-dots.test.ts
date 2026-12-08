// Guard: the only acceptable dot shows whether a human is online (and when they were last online).
// Status, unread, live, recording, bullet and decorative dots, and ping or radar animations, are banned.
// Use a word, a count, the agent orb, or nothing. Allow-list: none (no surface shows human presence).
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { test } from "node:test";

const root = process.cwd();
const DIRS = ["app", "components", "hooks", "lib", "marketing"];
const SMALL = "(?:0\\.5|0\\.75|1|1\\.5|2|2\\.5|3)";
const PULSE = /animate-ping|animate-pulse-ring|ping-ring|keyframes\s+(?:ping|breathe)/;
const NAMED = /\b(?:Recording|Status|Presence|Unread|Live)Dot\b|\bbg-dot\b|\b(?:os|card|status|live)-dot\b/;

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "node_modules" && name !== ".next" && name !== "jiggicons") walk(p, out);
    } else if (/\.(tsx|ts|css)$/.test(name) && !/\.test\./.test(name)) out.push(p);
  }
  return out;
}

function tags(source: string): string[] {
  const out: string[] = [];
  for (const m of source.matchAll(/<(?:span|div|i|b|motion\.span|motion\.div)\b/g)) {
    let i = (m.index ?? 0) + m[0].length;
    let depth = 0;
    while (i < source.length) {
      const c = source[i];
      if (c === "{") depth++;
      else if (c === "}") depth--;
      else if (c === ">" && depth === 0 && source[i - 1] !== "=") break;
      i++;
    }
    out.push(source.slice(m.index, i + 1));
  }
  return out;
}

export function isDotTag(tag: string): boolean {
  if (tag.length > 900 || !tag.includes("rounded-full")) return false;
  if (/transition-transform|translate-x|overflow-hidden|\bw-full|\bh-full|px-/.test(tag)) return false;
  const size = new RegExp(`(?<![\\w:\\[-])size-${SMALL}(?![\\w./])`);
  const h = new RegExp(`(?<![\\w:\\[-])h-${SMALL}(?![\\w./])`);
  const w = new RegExp(`(?<![\\w:\\[-])w-${SMALL}(?![\\w./])`);
  return size.test(tag) || (h.test(tag) && w.test(tag));
}

test("the app draws no dots, pings or radar", () => {
  const problems: string[] = [];
  for (const dir of DIRS) {
    for (const file of walk(join(root, dir))) {
      const rel = relative(root, file);
      const source = readFileSync(file, "utf8");
      if (file.endsWith(".tsx")) for (const t of tags(source)) if (isDotTag(t)) problems.push(`${rel}: ${t.slice(0, 80)}`);
      source.split("\n").forEach((line, i) => {
        if (PULSE.test(line) || NAMED.test(line)) problems.push(`${rel}:${i + 1}: ${line.trim().slice(0, 80)}`);
      });
    }
  }
  assert.deepEqual(problems, []);
});

test("the dot detector recognises a dot and spares bars and avatars", () => {
  assert.equal(isDotTag('<span className="size-2 rounded-full bg-success" />'), true);
  assert.equal(isDotTag('<div className="h-1.5 w-1.5 rounded-full" />'), true);
  assert.equal(isDotTag('<div className="h-1.5 w-full overflow-hidden rounded-full" />'), false);
  assert.equal(isDotTag('<span className="size-8 rounded-full" />'), false);
});
