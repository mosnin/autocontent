import { Button } from "@/components/ui/button";
import { ADMETOS_LOGIN_PATH, appOrigin } from "@/lib/admetos/config";
import { safeReturnTo, sameOriginPath } from "@/lib/admetos/flow";

// The whole sign-in (and sign-up) form while Admetos is Marketer's only
// sign-in: one action, inside the same AuthShell the Clerk forms use. A
// plain link — a top-level navigation into the issuer — never prefetched.
export function AdmetosSignIn({
  redirectUrl,
  error,
}: {
  redirectUrl?: string | null;
  error?: string | null;
}) {
  // The OAuth consent screen sends an absolute URL on our own origin.
  const returnTo = redirectUrl ? safeReturnTo(sameOriginPath(redirectUrl, appOrigin())) : null;
  const href = returnTo
    ? `${ADMETOS_LOGIN_PATH}?redirect_url=${encodeURIComponent(returnTo)}`
    : ADMETOS_LOGIN_PATH;
  return (
    <div className="flex w-full max-w-xs flex-col items-stretch gap-3">
      <Button asChild>
        <a href={href}>Continue with Admetos</a>
      </Button>
      {error ? (
        <p role="alert" className="text-center text-sm text-destructive">
          {error === "linked"
            ? "This account is linked to a different Admetos account."
            : "Sign-in didn't complete. Try again."}
        </p>
      ) : null}
    </div>
  );
}
