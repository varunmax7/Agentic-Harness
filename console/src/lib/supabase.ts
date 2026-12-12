/**
 * Supabase auth for the hosted console (ADR 0010).
 *
 * Both env vars present -> auth is on: the console shows a sign-in screen and attaches the
 * session's access token to every API call. Neither present -> auth is off, which is the
 * local `roc serve` case the API also treats as the single-operator mode. There is no third
 * state: a half-configured console that silently makes unauthenticated calls would fail at
 * the API with a 401 and look like a bug.
 *
 * `VITE_SUPABASE_ANON_KEY` is a public, publishable key — it is meant to ship in the bundle,
 * and the API never trusts it: it verifies the *user's* JWT against the project's JWKS.
 */
import { createClient, type SupabaseClient } from "@supabase/supabase-js";

const url = import.meta.env.VITE_SUPABASE_URL as string | undefined;
const anonKey = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined;

export const authEnabled = Boolean(url && anonKey);

export const supabase: SupabaseClient | null = authEnabled
  ? createClient(url!, anonKey!, {
      auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
    })
  : null;

/** The current access token, or null when auth is off or nobody is signed in. */
export async function accessToken(): Promise<string | null> {
  if (!supabase) return null;
  const { data } = await supabase.auth.getSession();
  return data.session?.access_token ?? null;
}
