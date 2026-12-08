import { SignUp } from "@clerk/nextjs";

import { AdmetosSignIn } from "@/components/auth/admetos-sign-in";
import { AuthShell } from "@/components/marketing/auth-shell";
import { isAdmetosEnabled } from "@/lib/admetos/config";
import { clerkAppearance } from "@/lib/marketing/clerk-appearance";

export default function SignUpPage() {
  return (
    <AuthShell>
      {/* Admetos owns account creation; a new account starts in onboarding. */}
      {isAdmetosEnabled() ? (
        <AdmetosSignIn redirectUrl="/onboarding" />
      ) : (
        <SignUp appearance={clerkAppearance} fallbackRedirectUrl="/onboarding" />
      )}
    </AuthShell>
  );
}
