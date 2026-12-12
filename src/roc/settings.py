import os
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RocSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ROC_", env_file=".env", extra="ignore")

    var_dir: Path = Path("var")
    config_dir: Path = Path("config")
    #: Postgres DSN for the shared harness store (ADR 0009). Unset -> SQLite under var_dir,
    #: which is what every test, every eval run and every local `roc run` uses. Contains a
    #: password, so never log it: `redacted_database_url()` is what may be printed.
    database_url: str | None = None
    #: Hosted-API authentication (ADR 0010). "auto" means "on when a Supabase project is
    #: configured"; `roc serve` refuses a non-loopback bind unless it resolves to "supabase".
    auth: Literal["auto", "off", "supabase"] = "auto"
    #: `https://<ref>.supabase.co` — public, safe to log.
    supabase_url: str | None = None
    #: Only for a project still on the legacy HS256 JWT secret; asymmetric keys use the JWKS
    #: endpoint and need nothing here. A secret: never log it.
    supabase_jwt_secret: str | None = None
    #: Comma-separated emails allowed to approve a write, resume a thread or set HALT.
    approvers: str | None = None
    #: Comma-separated extra origins the console may be served from (the Vercel URL).
    cors_origins: str | None = None
    llm_mode: Literal["live", "oracle", "mock"] = "live"
    tracing: Literal["off", "jsonl", "phoenix"] = "off"
    embeddings: Literal["onnx", "hash"] = "onnx"
    phoenix_endpoint: str = "http://localhost:6006"
    log_json: bool = False

    @field_validator(
        "database_url",
        "supabase_url",
        "supabase_jwt_secret",
        "approvers",
        "cors_origins",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        """`ROC_DATABASE_URL=` means "no DSN", not "a DSN that is the empty string".

        An env var is the only way to override a value already in `.env` (env vars outrank
        the dotenv file), so blanking one is how the test suite and CI opt out of a
        developer's configuration. Without this, `""` is truthy-adjacent enough to slip past
        an `is None` check — which is exactly how the checkpointer ended up handing psycopg
        an empty DSN and connecting to a local unix socket.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value


def get_settings() -> RocSettings:
    if "LANGGRAPH_STRICT_MSGPACK" not in os.environ:
        os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"
    return RocSettings()


def redacted_database_url(url: str | None) -> str:
    """`postgresql://user:***@host:5432/db`, safe to print in `roc doctor` and logs."""
    if not url:
        return "(unset — SQLite)"
    import re

    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", url)
