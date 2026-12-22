import Link from "next/link";
import { BrandMark } from "@/components/brand-logo";
import "./account.css";
import { SkipToContent } from "@/components/marketing/skip-to-content";
import { ThemeSwitch } from "@/components/marketing/theme-switch";
import type { ReactNode } from "react";

import { IntroDone } from "./intro-done";

export function AuthShell({ children }: { children: ReactNode }) {
  return (
    <div className="marketing-site flex min-h-screen flex-col">
      <IntroDone />
      <SkipToContent />
      <main id="main-content" className="ad-account">
        <section className="ad-panel" aria-label="Marketer account">
          <Link href="/" className="ad-mark" aria-label="Marketer home">
            <BrandMark priority className="w-8 dark:invert" />
          </Link>
          {children}
        </section>
      </main>
      <ThemeSwitch />
    </div>
  );
}
