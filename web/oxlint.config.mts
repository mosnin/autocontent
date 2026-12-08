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
      ignorePatterns: ["tests/**", "*.cjs", "components/jiggicons/**"],
      settings: {
        "design-system": {
          alias: { "@/": "" },
          primitives: "@/components/ui",
        },
      },
      rules: {
        // The generated Jiggicons sit below the primitives, so a primitive may
        // draw an icon; and an icon-only button is still found by its import.
        "design-system/one-way-imports": ["error", { layers: ["components/jiggicons", "components/ui", "components", "app"] }],
        "design-system/icon-button-label": ["error", { libraries: ["@/components/jiggicons", "jiggicons-react"] }],
      },
    },
    baseline,
  ),
);
