#!/usr/bin/env node
// Builds the Jiggicons components this app uses from jiggicons.icons.json.
//
// Public repositories may not hold the paid Jiggicons drawings (they are licensed
// to the key holder), so the output folder is gitignored and rebuilt here:
//   - with JIGGICONS_LICENSE_KEY set (hosts, CI with the secret, a maintainer's
//     machine after `npx jiggicons login`), every icon is fetched with the CLI;
//   - without a key (a fork, a contributor, offline CI), free icons come from the
//     runtime package and the rest use Lucide geometry,
//     so the app still builds, types and tests the same way.
// Runs before dev, build, typecheck and test. Never prints the key.
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";

const root = process.cwd();
const manifest = JSON.parse(readFileSync(join(root, "jiggicons.icons.json"), "utf8"));
const dir = resolve(root, manifest.dir ?? "src/components/jiggicons");
const runtime = manifest.runtime ?? "jiggicons-react";
const variants = manifest.variants ?? ["outline", "solid"];
const ids = [...new Set(manifest.icons)].sort();
const pascal = (id) => id.split("-").map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join("");
const ext = manifest.typescript === false ? "js" : "tsx";

const require = createRequire(join(root, "package.json"));
const free = require(runtime);

const storedKey = () => {
  const path = join(process.env.XDG_CONFIG_HOME ?? join(homedir(), ".config"), "jiggicons", "config.json");
  try {
    return Boolean(JSON.parse(readFileSync(path, "utf8")).key);
  } catch {
    return false;
  }
};
const licensed = Boolean(process.env.JIGGICONS_LICENSE_KEY?.trim()) || storedKey();
const stamp = join(dir, ".jiggicons-stamp");
const shapes = licensed ? null : readFileSync(new URL("./icon-fallback.mjs", import.meta.url), "utf8");
const wanted = JSON.stringify({ ids, variants, runtime, licensed, shapes });
if (existsSync(stamp) && readFileSync(stamp, "utf8") === wanted) process.exit(0);

rmSync(dir, { recursive: true, force: true });
mkdirSync(dir, { recursive: true });

if (licensed) {
  const bin = join(dirname(require.resolve("jiggicons/package.json")), "bin", "jiggicons.js");
  execFileSync(
    process.execPath,
    [bin, "add", ...ids, "--dir", dir, "--variants", variants.join(","), "--overwrite", "--format", manifest.format ?? "react"],
    { stdio: ["ignore", "ignore", "inherit"], env: { NODE_USE_ENV_PROXY: "1", ...process.env } },
  );
} else {
  const { fallback } = await import("./icon-fallback.mjs");
  const lines = [
    '"use client";',
    "// Generated. Lucide geometry is covered by /licenses/lucide.txt.",
    "/* eslint-disable */",
    `import { createJiggicon } from "${runtime}";`,
  ];
  for (const id of ids) {
    const name = pascal(id);
    lines.push(free[name] ? `export { ${name} } from "${runtime}";`
      : `export const ${name} = createJiggicon(${JSON.stringify(fallback(id, name))});`);
  }
  writeFileSync(join(dir, `index.${ext}`), lines.join("\n") + "\n");
}
writeFileSync(stamp, wanted);
console.log(`jiggicons: ${ids.length} icons (${licensed ? "licensed" : "free icons with Lucide fallbacks"})`);
