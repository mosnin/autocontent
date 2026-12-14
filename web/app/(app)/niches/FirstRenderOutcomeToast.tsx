"use client";

import * as React from "react";
import { toastActionError } from "@/lib/errors";

/** Says so when a new channel's first render could not start
 *  (createNicheAction in lib/actions.ts redirects here with the reason). */
export function FirstRenderOutcomeToast() {
  React.useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("first_render") === "failed") {
      const reason = params.get("reason") ?? "";
      toastActionError(
        reason || undefined,
        "Your channel was created, but the first render couldn't start.",
      );
      window.history.replaceState({}, "", "/niches");
    }
  }, []);
  return null;
}
