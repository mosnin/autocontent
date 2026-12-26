"use client";

// Square UI "marketing-dashboard" template theme-toggle, verbatim.
// Only change: Button imported from the template ui kit at square/ui.

import { WeatherMoon, WeatherSunny } from "@/components/jiggicons";
import { useTheme } from "next-themes";
import { Button } from "@/components/ui/button";

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();

  return (
    <Button
      className="rounded-full"
      variant="ghost"
      size="icon"
      onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
    >
      <WeatherSunny className="size-5 rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0" />
      <WeatherMoon className="absolute size-5 rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100" />
      <span className="sr-only">Toggle theme</span>
    </Button>
  );
}
