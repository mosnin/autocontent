import { ClerkProvider } from "@clerk/nextjs";
import { SiteShell } from "@/components/site-shell";
import { CommandPalette } from "@/components/command-palette";
import { RunConfirmProvider } from "@/components/run-confirm-dialog";
import {
  AdmetosAccount,
  AdmetosSignOutProvider,
  ClerkSignOutProvider,
} from "@/components/auth/sign-out";
import { isAdmetosEnabled } from "@/lib/admetos/config";

// Every protected page renders Clerk's <UserButton /> in the sidebar
// so static prerender always needs a real Clerk publishable key.
// Mark the whole group dynamic to keep CI builds (which only have a
// dummy key) green.
export const dynamic = "force-dynamic";

// Protected app group. Anything under (app)/ is rendered inside the
// sidebar shell. Auth itself still happens in `web/middleware.ts`.
export default function AppLayout({ children }: { children: React.ReactNode }) {
  // Sign in with Admetos replaces Clerk entirely: no ClerkProvider, no
  // UserButton, and sign-out goes through /api/auth/admetos/logout.
  if (isAdmetosEnabled()) {
    return (
      <AdmetosSignOutProvider>
        <RunConfirmProvider>
          <SiteShell account={<AdmetosAccount />}>{children}</SiteShell>
          <CommandPalette />
        </RunConfirmProvider>
      </AdmetosSignOutProvider>
    );
  }
  return (
    <ClerkProvider signInUrl="/sign-in" signUpUrl="/sign-up">
      <ClerkSignOutProvider>
        <RunConfirmProvider>
          <SiteShell>{children}</SiteShell>
          <CommandPalette />
        </RunConfirmProvider>
      </ClerkSignOutProvider>
    </ClerkProvider>
  );
}
