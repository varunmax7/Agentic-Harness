# Deploying ROC

`v1.0` was local by design. This is the hosted shape (ADR 0009, ADR 0010) and the exact steps
to stand it up. Everything here is reproducible offline up to the point where real accounts
are needed; those steps are marked **[you]** because they need a login this repo cannot have.

## The topology, and why it is three parties

```
  VERCEL                    FLY.IO                       SUPABASE
┌──────────────┐        ┌────────────────────┐       ┌──────────────────────┐
│ console/dist │──────> │ roc serve          │────-> │ Postgres             │
│ (static SPA) │  HTTPS │ FastAPI + RunWorker│       │  audit_events        │
│              │        │ volume: /data      │       │  approvals           │
│ Supabase JS  │        │   per-run world.db │       │  action_log          │
│  (sign-in)   │        │   traces, reports  │       │  runs, incidents     │
└──────────────┘        │   var/HALT         │       │  checkpoints*        │
       │                └────────────────────┘       │ Auth (email+password)│
       └───────────── user's JWT ──────────────────-> └──────────────────────┘
```

Vercel hosts the **console only**. It cannot host the API: a ROC run is a multi-second
background job owned by a thread pool that outlives the HTTP request that started it, and the
worker needs a real filesystem. Serverless functions provide neither.

What lives where, and why (ADR 0009): Postgres takes the state that is **shared and must
outlive any container** — the audit chain, approvals, the action log, and the graph
checkpoints, so a resume can happen on a different machine than the crash. The volume keeps
the state that **belongs to one run** — its `world.db` (I10 requires isolation per run),
traces, reports, and the `HALT` marker (I13 is a file check inside the executor, and keeping
it a file keeps the invariant exactly as it is tested).

## 1. Supabase **[you]**

1. Create a project. Note its **region** and ref.
2. **Connect** → copy the **Session pooler** URI. Not the direct connection (IPv6-only for
   new projects without the IPv4 add-on) and not the transaction pooler on 6543 (the
   LangGraph checkpointer prepares statements, which pgbouncer's transaction mode drops).
3. Authentication → Providers → keep **Email** on.
4. Authentication → **Users** → **Add user** → **Create new user**, with **Auto Confirm User**
   ticked. That is the only way an account is created: the console signs in with email and
   password and has no sign-up form (ADR 0010). No Site URL or redirect configuration is
   needed, because nothing redirects.

The schema needs no SQL from you: `open_harness_db` applies it on first connect
(`CREATE TABLE IF NOT EXISTS`, no destructive migrations), and the checkpointer runs its own
migrations once per process.

## 2. The API on Fly **[you]**

```bash
brew install flyctl && fly auth login
fly launch --no-deploy --name <your-app>          # or edit `app` in fly.toml
fly volumes create roc_data --size 1 --region <your region>

fly secrets set \
  ROC_DATABASE_URL='postgresql://postgres.<ref>:<pw>@aws-0-<region>.pooler.supabase.com:5432/postgres' \
  ROC_SUPABASE_URL='https://<ref>.supabase.co' \
  ROC_APPROVERS='you@example.com' \
  ROC_CORS_ORIGINS='https://<your-console>.vercel.app'

fly deploy --remote-only        # remote-only: Fly machines are amd64; this Mac builds arm64
```

`ROC_APPROVERS` is who may approve a write, resume a thread or set HALT. Everyone else who
signs in can only watch. Secrets go through `fly secrets`, never `fly.toml`.

Check it came up:

```bash
curl -s https://<your-app>.fly.dev/api/health          # {"status":"ok"}
curl -s https://<your-app>.fly.dev/api/runs            # 401 — auth is on
fly logs                                               # "api: auth=supabase, cors_origins=[...]"
```

A missing `ROC_SUPABASE_URL` stops the container at boot with exit code 2 rather than
publishing an open approval endpoint (ADR 0010). That is deliberate; if the app will not
start, read the first log line.

## 3. The console on Vercel **[you]**

```bash
cd console && vercel login && vercel link
vercel env add VITE_API_BASE            # https://<your-app>.fly.dev/api
vercel env add VITE_SUPABASE_URL        # https://<ref>.supabase.co
vercel env add VITE_SUPABASE_ANON_KEY   # Settings -> API Keys -> anon/publishable
vercel --prod
```

`VITE_*` values are baked into the bundle at build time and are public by construction; the
anon key is meant to ship in a browser. The API never trusts it — it verifies the *user's*
JWT against the project's JWKS.

Then put the resulting Vercel URL into `ROC_CORS_ORIGINS` on Fly (step 2) and redeploy the
API — `fly secrets set` restarts the machine by itself. Nothing needs Supabase's redirect
URLs, because password sign-in never leaves the page.

## Running it the same way locally first

Nothing above needs a cloud account to rehearse. The whole Postgres path runs against the
container in `docker-compose.yml`:

```bash
make postgres                                    # pgvector/pgvector:pg17 on 127.0.0.1:5433
make test-postgres                               # the backend's invariants on real Postgres
ROC_DATABASE_URL=postgresql://roc:roc@127.0.0.1:5433/roc \
  ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc run --scenario S01 --approver auto
ROC_DATABASE_URL=... uv run roc audit verify     # the chain, read back out of Postgres
```

And the image itself:

```bash
docker build -t roc-api:test .
docker run --rm roc-api:test                     # refuses to serve: no auth configured
```

## Known costs of this shape

- **The image is ~2.5 GB.** Dominated by `litellm` (227 MB) and `kubernetes` (119 MB, pulled
  in by `chromadb`), then `onnxruntime` (63 MB), `chromadb_rust_bindings` (52 MB) and
  `matplotlib` (37 MB). The API needs none of the last three at runtime —
  `ROC_EMBEDDINGS=hash` skips ONNX entirely and the charts are generated locally by
  `roc eval report` — so moving `chromadb`/`onnxruntime`/`matplotlib` to optional extras
  would cut it by roughly half. Not done here: it is a `pyproject.toml` refactor with real
  regression risk for the eval tooling and `make check`, and it does not block deploying.
- **One machine, deliberately.** `min_machines_running = 1` and no horizontal scaling,
  because a Fly volume is per-machine: two machines would each own a different `/data` — a
  different `HALT` marker and different per-run worlds — while sharing one Postgres. The
  shared half is safe to scale; the per-run half is not, and pretending otherwise would
  break I10/I13 silently.
- **`roc eval` never follows `ROC_DATABASE_URL`.** Eval runs keep their own SQLite store and
  checkpoints whatever is configured (I10), so the evidence matrix stays reproducible and
  cannot interfere with, or be polluted by, the hosted deployment.
- **Memory is still Chroma on the volume**, not pgvector. It works (one machine, one volume)
  and memory is best-effort by contract, so this was left rather than ported — but it is the
  one piece of state that would not survive moving to two machines.
- **The crash-resume suite does not run against the deployment.** It kills real processes with
  `os._exit(137)`, which is a local-process test by nature. The equivalent property *is*
  proven on Postgres: a run killed at CR3 left no checkpoint file on disk and a different
  process resumed it to RESOLVED with one write in the world
  (`tests/integration/test_postgres_backend.py`).
