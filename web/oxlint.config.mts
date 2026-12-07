import { defineConfig } from "oxlint";
import { withBaseline } from "outtrue";
import recommended from "outtrue/configs/recommended.json" with { type: "json" };
import baseline from "./lint/design-system-baseline.json" with { type: "json" };

// Design-system rules (outtrue's recommended set) and nothing else: Oxlint's
// own correctness rules stay off so this check means one thing. There is no
// src folder, so `@/` is the web root and the primitives are components/ui.
//
// The baseline holds the violations that predate these rules. A file may not
// go over its count, and a file under its count fails until the count is
// lowered, so the baseline only shrinks. After fixing violations, rewrite it
// with `npm run lint:ds:baseline`. The baseline needs this TypeScript config
// (a JSON config cannot import it), and Oxlint reads one config per folder.
export default defineConfig(
  withBaseline(
    {
      extends: [recommended],
      categories: { correctness: "off" },
      ignorePatterns: ["tests/**", "*.cjs"],
      settings: {
        "design-system": {
          alias: { "@/": "" },
          primitives: "@/components/ui",
        },
      },
    },
    baseline,
  ),
);
