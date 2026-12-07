import { SignUp } from "@clerk/nextjs";

import { AdmetosSignIn } from "@/components/auth/admetos-sign-in";
import { isAdmetosEnabled } from "@/lib/admetos/config";

export default function SignUpPage() {
  // Admetos owns account creation; a new account starts in onboarding.
  if (isAdmetosEnabled()) return <AdmetosSignIn redirectUrl="/onboarding" />;
  return (
    <main className="flex min-h-screen items-center justify-center bg-page p-4">
      {/* New accounts go straight into onboarding (create the first channel). */}
      <SignUp fallbackRedirectUrl="/onboarding" />
    </main>
  );
}
