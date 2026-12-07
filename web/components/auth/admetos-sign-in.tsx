import { Button } from "@/components/ui/button";
import { ADMETOS_LOGIN_PATH } from "@/lib/admetos/config";
import { safeReturnTo } from "@/lib/admetos/flow";

// The whole sign-in (and sign-up) page while Admetos is Marketer's only
// sign-in: one action. A plain link — a top-level navigation into the
// issuer — never prefetched.
export function AdmetosSignIn({
  redirectUrl,
  error,
}: {
  redirectUrl?: string | null;
  error?: string | null;
}) {
  const href = redirectUrl
    ? `${ADMETOS_LOGIN_PATH}?redirect_url=${encodeURIComponent(safeReturnTo(redirectUrl))}`
    : ADMETOS_LOGIN_PATH;
  return (
    <main className="flex min-h-screen items-center justify-center bg-page p-4">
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
    </main>
  );
}
