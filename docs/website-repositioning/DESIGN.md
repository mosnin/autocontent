# Marketer website repositioning

Mode: product_refinement. Baseline: mosnin/autocontent, origin/main a099a57ca7e5d14b5cb3b5d85783a4956213ecca. Branch: codex/marketer-website-positioning. User authorizes website repair and expansion while preserving the purchased Cortex template and campaign graphics. No live billing or deployment changes.

## Evidence and decisions

Repository inspected: homepage, navigation, feature and solution pages, billing/packs.py, products.ts, contact form, FAQ and sitemap. Source evidence describes implemented capabilities; it is not a live provider trial or customer outcome. Company OS and Symbolic tools were searched and unavailable. Pricing, Value, Influence context gates remain missing-integration. Strategy is a proposed positioning grounded in inspected source and user intent, not validated customer research.

Primary audience hypothesis: founders and small marketing teams with product expertise and recurring content work. Secondary: creators, ecommerce, agencies, local businesses and developers operating agents. No revenue, time-saved, conversion or ranking guarantees. Preserve the platform scope including video, search content and paid campaign drafts.

Critical journey: understand outcome → inspect appropriate product/solution → understand process and prerequisites → compare prepaid credits → create account or request a demo. Preserve app and auth; inspect links into them without pretending to run a paid generation.

Baseline findings: headline sells an agent rather than a result; inner pages explain implementation internals; homepage $5 video estimates contradict pricing page; pay-for-shipping copy contradicts usage billing; Most popular has no adoption evidence; generic social platform links imply nonexistent company profiles; Solutions is hidden in Resources. Existing animation, campaign assets, palette, typography, pill controls and page rhythm are the visual foundation.

## Visual plan resolved before implementation

Hierarchy: first an exact outcome headline, second a concrete mechanism and customer responsibility, third Get started and How it works. Product pages lead with the job, then an existing campaign image or product illustration, problem/benefit sections, workflow, fit/limits and relevant next steps. Quiet pricing disclosures stay readable beside commitments.

Composition: preserve homepage orbit, film, scrolling manifesto, feature rows, sticky product walkthrough, gallery, integration art and inverted final CTA. Expand inner pages with existing FeatureHero, SectionHeading, Reveal and SectionCta primitives. Preserve 1440px container and 20/32/40px responsive insets. Product, Solutions, Resources, Company, Pricing navigation order. Footer has Use cases, Product, Company, Resources, Legal.

Material: inherited warm light/dark surfaces, tokens, rounding and supplied artwork. No new design system or stock graphics. User-requested purchased graphics take precedence over generic skill defaults against decoration. No logos used as customer proof without evidence; campaign images are explicitly identified as illustrative artwork.

Details: inherited font roles and medium display weight; headline fitting checked at 390, 768 and 1440 widths. Meaningful links, no fake popular badge, complete currency/usage terms, consistent Get started labels. Existing motion primitives and reduced-motion alternatives. Avoid new changing-number or haptic controls because there is no corresponding task.

Responsive: hero CTAs wrap/stack at narrow width, feature rows and reading sections become one column; no fixed copy heights. Desktop menus remain within viewport; mobile disclosures cover identical categories. Focus, Escape dismissal and current-page state checked.

Alternative considered: an all-in-one autonomous marketing-department promise. Rejected because it implies strategy, demand and unattended delivery beyond source evidence. Selected direction retains the visual treatment with specific production outcomes. Self-review, no independent reviewer or representative user evidence.

## Gate record

0 scope pass; 1 opportunity conditional (user diagnosis plus source); 2 audience conditional (hypothesis); 3 value conditional (mechanism evidence, no measured outcome); 4 positioning resolved for implementation; 5 scope pass; 6 journey planned; 7 IA resolved; 8 interactions preserve and repair; 9 copy inventory in source; 10 persuasion use demonstration, useful guides and voluntary next step; 11 visual plan resolved with supplied-theme constraint; 12 existing system retained; 13 accessibility pending runtime; 14 unsupported claims removed; 15 existing auth/application states retained; 16 local verification pending; 17 customer and production acceptance pending. No numerical premium rating claimed.

Final responsive correction: expanded desktop links and separate auth actions begin at 1280px. At intermediate widths the original expandable pill handles navigation. At wide widths the pill participates in flex layout so it cannot cover Product/Solutions/Resources/Company. This small layout adaptation preserves the supplied controls and removes an observed 1024px collision.

## No dots

The only acceptable dot shows whether a human is online, plus when they were last online. No status,
unread, live, recording, bullet or decorative dots, and no ping or radar animations anywhere in the app or
the marketing site: use a word, a count, the agent orb, or nothing. `web/tests/no-dots.test.ts` enforces it.
