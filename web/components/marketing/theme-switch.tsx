"use client";

import { useIntroDone } from "@/lib/marketing/intro";
import { WeatherMoon, WeatherSunny } from "@/components/jiggicons";
import { useTheme } from "next-themes";
import { useSyncExternalStore, type ReactNode } from "react";

function useIsMounted(): boolean {
  return useSyncExternalStore(
    () => () => {},
    () => true,
    () => false
  );
}

export function ThemeSwitch(): ReactNode {
  const mounted = useIsMounted();
  const introDone = useIntroDone();
  const { setTheme, resolvedTheme } = useTheme();

  const toggleTheme = (): void => {
    setTheme(resolvedTheme === "dark" ? "light" : "dark");
  };

  if (!introDone) return null;

  if (!mounted) {
    return (
      <div className="fixed right-6 bottom-6 z-50">
        <button
          className="bg-foreground/10 size-10 cursor-not-allowed rounded-full opacity-30"
          aria-label="Toggle theme"
          disabled
        />
      </div>
    );
  }

  const isDark = resolvedTheme === "dark";

  return (
    <div className="fixed right-6 bottom-6 z-50">
      <button
        onClick={toggleTheme}
        className="focus-ring bg-muted text-foreground flex size-10 cursor-pointer items-center justify-center rounded-full opacity-30 shadow-lg transition-opacity duration-300 hover:opacity-100 hover:shadow-xl focus-visible:opacity-100"
        aria-label={isDark ? "Switch to light theme" : "Switch to dark theme"}
        aria-pressed={isDark}
        type="button"
      >
        {isDark ? (
          <WeatherSunny className="size-5" aria-hidden="true" />
        ) : (
          <WeatherMoon className="size-5" aria-hidden="true" />
        )}
      </button>
    </div>
  );
}
