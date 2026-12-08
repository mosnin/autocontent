import * as React from "react";
import Link from "next/link";

import { BrandLogo, type Brand } from "@/components/vendor-logo";

const COLUMNS: Array<{
  heading: string;
  links: Array<{ label: string; href: string }>;
}> = [
  {
    heading: "Product",
    links: [
      { label: "All features", href: "/features" },
      { label: "Studio video", href: "/features/video" },
      { label: "Press articles", href: "/features/articles" },
      { label: "Automation & agents", href: "/features/automation" },
      { label: "Analytics & spend", href: "/features/analytics" },
      { label: "Pricing", href: "/pricing" },
    ],
  },
  {
    heading: "Solutions",
    links: [
      { label: "Overview", href: "/use-cases" },
      { label: "Creators", href: "/use-cases/creators" },
      { label: "Ecommerce", href: "/use-cases/ecommerce" },
      { label: "SaaS", href: "/use-cases/saas" },
      { label: "Agencies", href: "/use-cases/agencies" },
      { label: "Local business", href: "/use-cases/local-business" },
      { label: "AI agents", href: "/use-cases/ai-agents" },
    ],
  },
  {
    heading: "Learn",
    links: [
      { label: "Resources", href: "/resources" },
      { label: "Quickstart", href: "/resources/quickstart" },
      { label: "API & MCP", href: "/resources/api" },
      { label: "First channel guide", href: "/resources/guides/first-channel" },
      { label: "SEO articles guide", href: "/resources/guides/seo-articles" },
      {
        label: "Agent-driven marketing",
        href: "/resources/guides/agent-driven-marketing",
      },
      { label: "Changelog", href: "/resources/changelog" },
      { label: "FAQ", href: "/resources/faq" },
    ],
  },
  {
    heading: "Company",
    links: [
      { label: "About", href: "/company" },
      { label: "Contact sales", href: "/company" },
      { label: "Log in", href: "/sign-in" },
      { label: "Sign up", href: "/sign-up" },
    ],
  },
  {
    heading: "Legal",
    links: [
      { label: "Terms", href: "/legal/terms" },
      { label: "Privacy", href: "/legal/privacy" },
      { label: "Acceptable use", href: "/legal/acceptable-use" },
      { label: "Cookies", href: "/legal/cookies" },
      { label: "DPA", href: "/legal/dpa" },
      { label: "Subprocessors", href: "/legal/subprocessors" },
      { label: "Refunds", href: "/legal/refund" },
    ],
  },
];

const SOCIALS: Array<{ label: string; href: string; brand: Brand }> = [
  { label: "X", href: "https://x.com", brand: "x" },
  { label: "GitHub", href: "https://github.com", brand: "github" },
  { label: "YouTube", href: "https://youtube.com", brand: "youtube" },
];

export function MarketingFooter() {
  return (
    <footer className="border-t border-border bg-white">
      <div className="mx-auto max-w-7xl px-6 py-16 md:py-20">
        <div className="grid gap-12 md:grid-cols-[1.3fr_repeat(5,1fr)] md:gap-8">
          <div>
            <Link className="flex items-center gap-2" href="/">
              <svg
                aria-hidden
                className="size-4.5 text-foreground"
                fill="none"
                stroke="currentColor"
                strokeLinecap="round"
                strokeWidth="2.25"
                viewBox="0 0 24 24"
              >
                <path d="M21 12a9 9 0 1 1-2.64-6.36" />
                <path d="M21 3v6h-6" />
              </svg>
              <span className="font-display text-[15px] font-medium tracking-tight text-foreground">
                marketer.sh
              </span>
            </Link>
            <p className="mt-4 max-w-[26ch] text-sm leading-relaxed text-muted-foreground">
              The autonomous marketing platform. One brief in, video and
              articles out, every dollar under a cap.
            </p>
            <div className="mt-6 flex items-center gap-2">
              {SOCIALS.map((s) => (
                <a
                  aria-label={s.label}
                  className="flex size-9 items-center justify-center rounded-full border border-border text-muted-foreground transition-colors hover:border-border hover:text-foreground"
                  href={s.href}
                  key={s.label}
                  rel="noreferrer"
                  target="_blank"
                >
                  <BrandLogo brand={s.brand} className="size-4" />
                </a>
              ))}
            </div>
          </div>

          {COLUMNS.map((col) => (
            <nav aria-label={col.heading} key={col.heading}>
              <p className="font-mono text-[11px] font-medium uppercase tracking-[0.2em] text-muted-foreground">
                {col.heading}
              </p>
              <ul className="mt-4 space-y-2.5">
                {col.links.map((l) => (
                  <li key={`${l.href}-${l.label}`}>
                    <Link
                      className="text-sm text-muted-foreground transition-colors hover:text-foreground"
                      href={l.href}
                    >
                      {l.label}
                    </Link>
                  </li>
                ))}
              </ul>
            </nav>
          ))}
        </div>

        <div className="mt-14 flex flex-col gap-4 border-t border-border pt-6 text-xs text-muted-foreground sm:flex-row sm:items-center sm:justify-between">
          <p>© {new Date().getFullYear()} marketer.sh. All rights reserved.</p>
          <p className="flex items-center gap-1.5">
            Built for humans and their agents.
          </p>
        </div>
      </div>
    </footer>
  );
}
