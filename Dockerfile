# The ROC API + worker (ADR 0009). The console is built and hosted separately (Vercel);
# this image serves `/api` only, which is why `console/dist` is absent and `create_app`'s
# static-file mount simply stays inactive.
#
# Python 3.12: `uv.lock` is resolved for it, and chromadb/onnxruntime have the widest wheel
# coverage there (the same reason README's troubleshooting table gives).
FROM python:3.12-slim-bookworm

# uv, copied from its own distroless image — no curl-pipe-sh install step.
COPY --from=ghcr.io/astral-sh/uv:0.9.9 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1

WORKDIR /app

# Dependencies first, as their own layer: they change far less often than the source, so a
# code-only deploy reuses this layer.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-install-project

# `src` because the package lives there (hatch's wheel target), plus the three directories
# the harness reads at runtime: prompts, config, and the frozen scenario/runbook/memory data
# (I12 — frozen since P2, baked into the image rather than mounted).
COPY src ./src
COPY prompts ./prompts
COPY config ./config
COPY data ./data
RUN uv sync --locked

# The worker's own state, on the volume Fly mounts here: per-run world.db, traces, reports,
# and the HALT marker (I10/I13 stay file-based on purpose — see ADR 0009).
ENV ROC_VAR_DIR=/data \
    PATH="/app/.venv/bin:$PATH"
VOLUME ["/data"]
EXPOSE 8080

# Not loopback — which is exactly why `roc serve` refuses to start here unless
# ROC_SUPABASE_URL is configured (ADR 0010's fail-closed bind check).
CMD ["roc", "serve", "--host", "0.0.0.0", "--port", "8080"]
