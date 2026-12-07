import { SignIn } from "@clerk/nextjs";

import { AdmetosSignIn } from "@/components/auth/admetos-sign-in";
import { isAdmetosEnabled } from "@/lib/admetos/config";

type Props = { searchParams: Promise<Record<string, string | string[] | undefined>> };

const one = (v: string | string[] | undefined) => (typeof v === "string" ? v : null);

// Real Clerk sign-in, or the single Admetos action when that is configured.
// Every signed-out CTA in the app points here; the catch-all segment lets
// Clerk handle its multi-step sub-routes.
export default async function SignInPage({ searchParams }: Props) {
  if (isAdmetosEnabled()) {
    const params = await searchParams;
    return <AdmetosSignIn redirectUrl={one(params.redirect_url)} error={one(params.error)} />;
  }
  return (
    <main className="flex min-h-screen items-center justify-center bg-page p-4">
      {/* Land on the suite launcher so users pick a product, not a legacy
          single-dashboard view. */}
      <SignIn fallbackRedirectUrl="/home" />
    </main>
  );
}
