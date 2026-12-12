# 0010 — Supabase auth, and who is allowed to approve a write

**Status:** Accepted

## Context

The API shipped with no authentication, correctly: `roc serve` bound `127.0.0.1` and the only
caller was the person at the keyboard (§9.14.2). Hosting it (ADR 0009) makes
`POST /api/approvals/{id}` and `PUT /api/admin/halt` reachable from the internet, and an open
approval endpoint would make this project's central claim — a human approves every write
(I2) — simply false in the one deployment anybody can actually see. Worse than having no
demo.

Two things had to be decided, not just "add login":

1. **What the levels are.** Reading an incident and approving a write are different acts.
2. **Where the approver's name comes from.** `POST /api/approvals/{id}` took `approver` from
   the *request body* — the client said who approved. Fine for one local operator; once the
   endpoint is public it means the governance record ("decided by <x>", in the `approvals`
   table and the hash-chained audit log) proves nothing at all.

## Decision

**Two levels.** *viewer* — any signed-in Supabase user: list runs, read reports, watch the
event stream, start a run. *approver* — a signed-in user whose email is in `ROC_APPROVERS`:
decide an approval, resume a thread, set or clear HALT. An approver attempt by a
non-allowlisted user is a 403 (not 401 — they proved who they are and the answer is still no)
and is logged with the email.

**The authenticated identity is the approver.** `service.resolve_approver` is the one place
that decides whose name is recorded. With auth on it is the token's verified email; a body
naming someone else is **refused with a 403**, not silently overridden, so an impersonation
attempt surfaces instead of being quietly rewritten. The check runs before the approval's
existence check: it needs no I/O, and "you cannot approve as someone else" is a clearer
answer than a 404 about an id the caller may have got right. With auth off the body still
supplies it, because there is no identity to take it from — that is `v1.0`'s shape and every
existing test keeps passing unchanged.

**Fail closed on the bind.** `require_auth_for_bind` refuses to start `roc serve` on a
non-loopback address unless auth resolves to `supabase`, with exit code 2. §9.14.2's
"loopback only" rule is thereby replaced by something stronger rather than dropped: the
container's own `CMD` binds `0.0.0.0`, so forgetting `ROC_SUPABASE_URL` stops the deployment
at boot instead of publishing an open console. Verified inside the built image, not just
locally.

**Email and password, not a magic link.** Magic link was tried first and reverted: a link has
to return to a configured redirect URL, and Supabase's default is `localhost:3000`, so the
very first sign-in attempt failed *after* the user had left the app — a dead `localhost` tab,
with nothing in the console to explain it. A password round-trips inside the page, so there is
no redirect to misconfigure. Supabase stores and verifies it; this app never sees it. Users
are created in the Supabase dashboard; there is deliberately no self-service sign-up, since an
address must be in `ROC_APPROVERS` to do anything but watch.

**Tokens are verified locally against the project's JWKS** (ES256/RS256, the default for new
Supabase projects), with the legacy HS256 shared secret supported when
`ROC_SUPABASE_JWT_SECRET` is set. The token's own header picks the path, so either project
vintage works with no configuration gymnastics, and no per-request network call to Supabase
is needed.

**CORS names the console's origin explicitly.** No wildcard: `*` with credentials would let
any page a signed-in approver happens to visit call the API with their bearer token.

## Consequences

- `principal_from_request` honours an `app.state.principal_resolver` override, which is the
  single seam the API tests use to exercise the authorised, refused and unauthenticated
  paths with no Supabase project and no network call.
- **`EventSource` cannot carry a bearer token** (the browser API allows no request headers),
  so the console's audit stream had to be rewritten as a `fetch` + `ReadableStream` reader
  that parses SSE frames itself and sends `Last-Event-ID` on reconnect. That incidentally
  fixed a real bug: the old hook swallowed every failure in `onerror`, so a stream that never
  connected rendered as "No events yet" — identical to a run that had emitted nothing. The
  new one reports the error to the page.
- The console is now two modes in one bundle: both `VITE_SUPABASE_*` vars set means sign-in
  is required and the token is attached to every call; neither set means local
  single-operator mode. A half-configured console would make unauthenticated calls and get
  401s that look like a bug, so `authEnabled` requires both.
- Anyone who can sign in can **start** a run, which consumes CPU on the worker. That is the
  deliberate trade for a demo anyone can look at; it is bounded by the run budgets (§9.7) and
  a single machine's concurrency, and tightening it to the allowlist is a one-line change to
  `start_run`'s dependency.
- `roc approve` on the CLI is unchanged and still writes directly to the store. On a hosted
  deployment that path is only reachable by someone with the database URL, i.e. an operator,
  not a console user — worth knowing when reading an audit row whose actor is not an email.
