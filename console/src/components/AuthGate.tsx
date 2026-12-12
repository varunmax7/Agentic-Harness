/**
 * Sign-in gate for the hosted console (ADR 0010).
 *
 * Auth off (no `VITE_SUPABASE_*`, i.e. local `roc serve`) -> renders children immediately, so
 * nothing about the local experience changes. Auth on -> nothing renders until there is a
 * session, because every API call would 401 anyway and an empty console looks like a broken
 * one.
 *
 * Magic link rather than a password: the approver allowlist is a list of email addresses
 * (`ROC_APPROVERS`), so proving control of the address is exactly the check that matters, and
 * there is no password for this app to store, leak or reset.
 */
import { useEffect, useState, type ReactNode } from "react";
import type { Session } from "@supabase/supabase-js";
import { LogIn, Mail } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { authEnabled, supabase } from "@/lib/supabase";

export function useSession(): { session: Session | null; loading: boolean } {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(authEnabled);

  useEffect(() => {
    if (!supabase) return;
    void supabase.auth.getSession().then(({ data }) => {
      setSession(data.session);
      setLoading(false);
    });
    const { data: subscription } = supabase.auth.onAuthStateChange((_event, next) => {
      setSession(next);
      setLoading(false);
    });
    return () => subscription.subscription.unsubscribe();
  }, []);

  return { session, loading };
}

function SignIn() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const send = async () => {
    if (!supabase || !email.trim()) return;
    setBusy(true);
    setError(null);
    const { error: sendError } = await supabase.auth.signInWithOtp({
      email: email.trim(),
      options: { emailRedirectTo: window.location.origin },
    });
    setBusy(false);
    if (sendError) setError(sendError.message);
    else setSent(true);
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <div className="w-full max-w-sm rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-6">
        <div className="mb-1 text-sm font-semibold">ROC Ops Console</div>
        <p className="mb-5 text-xs text-[var(--color-fg-muted)]">
          Sign in to view incidents. Approving a write, resuming a thread and the HALT switch
          additionally require an allowlisted address.
        </p>
        {sent ? (
          <div className="flex items-start gap-2 rounded-md border border-[var(--color-border)] p-3 text-xs">
            <Mail className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-status-resolved)]" />
            <span>
              Check <span className="font-mono-ids">{email}</span> for a sign-in link. You can
              close this tab; the link opens the console signed in.
            </span>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <Input
              type="email"
              autoComplete="email"
              placeholder="you@example.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void send();
              }}
            />
            <Button onClick={() => void send()} disabled={busy || !email.trim()}>
              <LogIn className="mr-2 h-4 w-4" />
              {busy ? "Sending…" : "Email me a sign-in link"}
            </Button>
            {error && (
              <div className="text-xs text-[var(--color-status-failed)]">{error}</div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export function AuthGate({ children }: { children: ReactNode }) {
  const { session, loading } = useSession();

  if (!authEnabled) return <>{children}</>;
  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center text-xs text-[var(--color-fg-muted)]">
        Checking your session…
      </div>
    );
  }
  if (!session) return <SignIn />;
  return <>{children}</>;
}

export function SignedInAs() {
  const { session } = useSession();
  if (!authEnabled || !session) return null;
  return (
    <div className="mt-auto flex flex-col gap-1 px-1 pt-4 text-xs text-[var(--color-fg-muted)]">
      <span className="truncate" title={session.user.email ?? ""}>
        {session.user.email}
      </span>
      <button
        type="button"
        className="self-start underline hover:text-[var(--color-fg)]"
        onClick={() => void supabase?.auth.signOut()}
      >
        Sign out
      </button>
    </div>
  );
}
