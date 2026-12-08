import * as React from "react";

import { VignetteCard, type VignetteScene } from "./vignette-card";
import { ArrowRight } from "@/components/jiggicons";

/**
 * Feature link card: composes `<VignetteCard>` (Amendment 2 card
 * language) with the illustration staged in the vignette frame and a
 * quiet arrow link pinned to the bottom. Whole card is clickable.
 *
 * Props are backward compatible with the original FeatureCard; `scene`
 * is a new optional wash selector.
 */
export function FeatureCard({
  title,
  description,
  href,
  linkLabel = "Learn more",
  kicker,
  illustration,
  scene = "pearl",
  className,
}: {
  title: string;
  description: string;
  href: string;
  linkLabel?: string;
  kicker?: string;
  illustration?: React.ReactNode;
  scene?: VignetteScene;
  className?: string;
}) {
  return (
    <VignetteCard
      className={className}
      description={description}
      footer={
        <span className="inline-flex items-center gap-1.5 text-sm font-medium text-foreground">
          {linkLabel}
          <ArrowRight className="size-3.5 transition-transform duration-200 group-hover:translate-x-0.5" aria-hidden />
        </span>
      }
      href={href}
      kicker={kicker}
      scene={scene}
      title={title}
      vignette={illustration ?? null}
    />
  );
}
