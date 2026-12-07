import { ClerkProvider } from "@clerk/nextjs";

import { isAdmetosEnabled } from "@/lib/admetos/config";

export const dynamic = "force-dynamic";

export default function SignUpLayout({ children }: { children: React.ReactNode }) {
  // Under Sign in with Admetos, Clerk is not loaded at all.
  if (isAdmetosEnabled()) return <>{children}</>;
  return (
    <ClerkProvider signInUrl="/sign-in" signUpUrl="/sign-up">
      {children}
    </ClerkProvider>
  );
}
