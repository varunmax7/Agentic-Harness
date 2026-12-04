"""Router factory (§P4.3): builds a ``litellm.Router`` from ``config/models.yaml``.

``live`` mode builds a router from the real configured models (§9.2.3): healing on gets
fallbacks + retries, healing off is primary-only with ``num_retries=0``. ``oracle``/``mock``
modes build a router over three dummy deployments (``openai/oracle-{primary,secondary,local}``)
with a dummy key; every call passes ``mock_response``, so nothing ever leaves the machine.
"""

import os
from typing import Any, Literal

from litellm import Router  # type: ignore[attr-defined]

from roc.config import ModelsConfig

ORACLE_API_KEY = "sk-oracle-unused"
ORACLE_MODEL_LIST: list[dict[str, Any]] = [
    {
        "model_name": "primary",
        "litellm_params": {"model": "openai/oracle-primary", "api_key": ORACLE_API_KEY},
    },
    {
        "model_name": "secondary",
        "litellm_params": {"model": "openai/oracle-secondary", "api_key": ORACLE_API_KEY},
    },
    {
        "model_name": "local",
        "litellm_params": {"model": "openai/oracle-local", "api_key": ORACLE_API_KEY},
    },
]


def build_router(
    *,
    llm_mode: Literal["live", "oracle", "mock"],
    healing: bool,
    models: ModelsConfig | None = None,
) -> Router:
    if llm_mode in ("oracle", "mock"):
        if healing:
            return Router(
                model_list=ORACLE_MODEL_LIST,
                fallbacks=[{"primary": ["secondary", "local"]}],
                num_retries=2,
            )
        return Router(model_list=ORACLE_MODEL_LIST, fallbacks=[], num_retries=0)

    if models is None:
        raise ValueError("live llm_mode requires a loaded ModelsConfig")

    model_list: list[dict[str, Any]] = []
    for role, spec in models.roles.items():
        params: dict[str, Any] = {"model": spec.model}
        if spec.api_key_env:
            key = os.environ.get(spec.api_key_env)
            if key:
                params["api_key"] = key
        if spec.api_base:
            params["api_base"] = spec.api_base
        model_list.append({"model_name": role, "litellm_params": params})

    if healing:
        return Router(
            model_list=model_list,
            fallbacks=models.router.fallbacks,
            num_retries=models.router.num_retries,
            allowed_fails=models.router.allowed_fails,
            cooldown_time=models.router.cooldown_time,
        )
    return Router(
        model_list=model_list,
        fallbacks=models.healing_off_router.fallbacks,
        num_retries=models.healing_off_router.num_retries,
    )
