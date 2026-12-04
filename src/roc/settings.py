import os
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class RocSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ROC_", env_file=".env", extra="ignore")

    var_dir: Path = Path("var")
    config_dir: Path = Path("config")
    llm_mode: Literal["live", "oracle", "mock"] = "live"
    tracing: Literal["off", "jsonl", "phoenix"] = "off"
    embeddings: Literal["onnx", "hash"] = "onnx"
    phoenix_endpoint: str = "http://localhost:6006"
    log_json: bool = False


def get_settings() -> RocSettings:
    if "LANGGRAPH_STRICT_MSGPACK" not in os.environ:
        os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"
    return RocSettings()
