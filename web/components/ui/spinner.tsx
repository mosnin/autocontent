"use client";

import { SpinnerArc } from "@/components/jiggicons";
import { cn } from "@/lib/utils";

export const Spinner = (props: Omit<React.ComponentProps<"svg">, "ref" | "onPlay">) => {
  const { "aria-label": ariaLabel, className, ...rest } = props;

  return (
    <SpinnerArc animate="none"
      title={ariaLabel ?? "Loading"}
      className={cn("size-4 animate-spin", className)}
      data-slot="spinner"
      role="status"
      {...rest}
    />
  );
};
