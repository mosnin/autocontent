// ESLint flat config: Next's recommended rules (core web vitals) plus its
// TypeScript rules, through the eslintrc compatibility layer that
// eslint-config-next 15 needs. `npm run lint` runs it; `next build` runs it
// too, so an error here fails a build and a warning does not.
// Design-system rules live in oxlint.config.mts (`npm run lint:ds`).
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { FlatCompat } from "@eslint/eslintrc";

const compat = new FlatCompat({
  baseDirectory: dirname(fileURLToPath(import.meta.url)),
});

const eslintConfig = [
  {
    ignores: [
      "node_modules/**",
      ".next/**",
      "out/**",
      "build/**",
      "next-env.d.ts",
      "public/**",
      // Generated from the Framer export by scripts/opsra_extract.py and
      // marked do-not-edit: fix the extractor, not its output.
      "components/site/home.tsx",
      "components/site/home-nohero.tsx",
      "components/site/page-full.tsx",
      "components/site/shell.tsx",
    ],
  },
  ...compat.extends("next/core-web-vitals", "next/typescript"),
  {
    // CommonJS scripts load their dependencies with require().
    files: ["**/*.cjs"],
    rules: { "@typescript-eslint/no-require-imports": "off" },
  },
];

export default eslintConfig;
