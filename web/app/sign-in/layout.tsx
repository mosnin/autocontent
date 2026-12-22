import { ClerkProvider } from "@clerk/nextjs";

import { isAdmetosEnabled } from "@/lib/admetos/config";

export const dynamic = "force-dynamic";

export default function SignInLayout({ children }: { children: React.ReactNode }) {
  // Under Sign in with Admetos, Clerk is not loaded at all.
  if (isAdmetosEnabled()) return <>{children}</>;
  return (
    <ClerkProvider
      signInUrl="/sign-in"
      signUpUrl="/sign-up"
      localization={{
        signIn: {
          start: { title: "Sign in", titleCombined: "Sign in", subtitle: "Continue to Marketer.", subtitleCombined: "Continue to Marketer." },
        },
        signUp: {
          start: { title: "Create an account", titleCombined: "Create an account", subtitle: "Continue to Marketer.", subtitleCombined: "Continue to Marketer." },
        },
      }}
    >
      {children}
    </ClerkProvider>
  );
}
