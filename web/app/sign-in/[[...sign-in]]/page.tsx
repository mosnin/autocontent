import { redirect } from "next/navigation";
import { safeReturnTo, sameOriginPath } from "@/lib/admetos/flow";
import { SignIn } from "@clerk/nextjs";

import { AdmetosSignIn } from "@/components/auth/admetos-sign-in";
import { AuthShell } from "@/components/marketing/auth-shell";
import { ADMETOS_LOGIN_PATH, appOrigin, isAdmetosEnabled } from "@/lib/admetos/config";
import { clerkAppearance } from "@/lib/marketing/clerk-appearance";

type Props = { searchParams: Promise<Record<string, string | string[] | undefined>> };

const one = (v: string | string[] | undefined) => (typeof v === "string" ? v : null);

// Real Clerk sign-in, or the single Admetos action when that is configured.
// Every signed-out CTA in the app points here; the catch-all segment lets
// Clerk handle its multi-step sub-routes.
export default async function SignInPage({ searchParams }: Props) {
  if (isAdmetosEnabled()) {
    const params = await searchParams;
    if (!params.error) {
      const next = safeReturnTo(sameOriginPath(one(params.redirect_url), appOrigin()));
      redirect(`${ADMETOS_LOGIN_PATH}?redirect_url=${encodeURIComponent(next)}`);
    }
    return (
      <AuthShell>
        <AdmetosSignIn redirectUrl={one(params.redirect_url)} error={one(params.error)} />
      </AuthShell>
    );
  }
  return (
    <AuthShell>
      <SignIn appearance={clerkAppearance} fallbackRedirectUrl="/home" />
    </AuthShell>
  );
}
