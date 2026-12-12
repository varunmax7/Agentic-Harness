/**
 * Sign-in gate for the hosted console (ADR 0010).
 *
 * Auth off (no `VITE_SUPABASE_*`, i.e. local `roc serve`) -> renders children immediately, so
 * nothing about the local experience changes. Auth on -> nothing renders until there is a
 * session, because every API call would 401 anyway and an empty console looks like a broken
 * one.
 *
 * Email + password, not a magic link. A link has to come back to a configured redirect URL,
 * and when that is wrong it fails *after* the user has left the app — the first sign-in
 * attempt landed on `localhost` and looked broken. A password round-trips entirely inside the
 * page, so there is nothing to misconfigure. Supabase stores and checks it; this app never
 * sees or keeps it.
 *
 * Users are created in the Supabase dashboard (Authentication -> Users -> Add user), which is
 * also the only place they can be removed — there is deliberately no self-service sign-up,
 * because an address has to be in `ROC_APPROVERS` to do anything but watch anyway.
 */
import { useEffect, useState, type ReactNode } from "react";
import type { Session } from "@supabase/supabase-js";
import { LogIn } from "lucide-react";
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
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const canSubmit = email.trim().length > 3 && password.length > 0 && !busy;

  const signIn = async () => {
    if (!supabase || !canSubmit) return;
    setBusy(true);
    setError(null);
    const { error: signInError } = await supabase.auth.signInWithPassword({
      email: email.trim(),
      password,
    });
    setBusy(false);
    // On success `onAuthStateChange` swaps this screen out, so there is nothing to do here.
    if (signInError) setError(signInError.message);
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <div className="w-full max-w-sm rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-6">
        <div className="mb-1 text-sm font-semibold">ROC Ops Console</div>
        <p className="mb-5 text-xs text-[var(--color-fg-muted)]">
          Sign in to view incidents. Approving a write, resuming a thread and the HALT switch
          additionally require an allowlisted address.
        </p>
        <div className="flex flex-col gap-3">
          <Input
            type="email"
            autoComplete="username"
            placeholder="you@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
          <Input
            type="password"
            autoComplete="current-password"
            placeholder="Password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void signIn();
            }}
          />
          <Button onClick={() => void signIn()} disabled={!canSubmit}>
            <LogIn className="mr-2 h-4 w-4" />
            {busy ? "Signing in…" : "Sign in"}
          </Button>
          {error && <div className="text-xs text-[var(--color-status-failed)]">{error}</div>}
        </div>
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
