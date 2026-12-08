"use client";

import * as React from "react";
import { useClerk } from "@clerk/nextjs";

import { ADMETOS_LOGOUT_PATH } from "@/lib/admetos/config";

// Provider-agnostic sign-out for client components. The (app) layout mounts
// the Clerk or the Admetos provider; components call useSignOut() and never
// import an identity SDK themselves.

type SignOut = () => Promise<void>;

const SignOutContext = React.createContext<SignOut | null>(null);

export function useSignOut(): SignOut {
  const signOut = React.useContext(SignOutContext);
  return (
    signOut ??
    (async () => {
      window.location.href = "/";
    })
  );
}

export function ClerkSignOutProvider({ children }: { children: React.ReactNode }) {
  const { signOut } = useClerk();
  const value = React.useCallback(() => signOut({ redirectUrl: "/" }), [signOut]);
  return <SignOutContext.Provider value={value}>{children}</SignOutContext.Provider>;
}

// Sign-out is a POST (a cross-site link cannot sign anyone out), so the
// programmatic path submits the same form the sidebar renders.
function postLogout() {
  const form = document.createElement("form");
  form.method = "POST";
  form.action = ADMETOS_LOGOUT_PATH;
  document.body.appendChild(form);
  form.submit();
}

export function AdmetosSignOutProvider({ children }: { children: React.ReactNode }) {
  const value = React.useCallback(async () => postLogout(), []);
  return <SignOutContext.Provider value={value}>{children}</SignOutContext.Provider>;
}

/** The sidebar's account slot under Admetos. */
export function AdmetosAccount() {
  return (
    <form method="POST" action={ADMETOS_LOGOUT_PATH}>
      <button type="submit" className="text-sm text-muted-foreground hover:text-foreground">
        Sign out
      </button>
    </form>
  );
}
