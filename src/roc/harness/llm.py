"""The LLM gateway (§P4.4). Invariant I1: this is the *only* module (besides
``llm_router.py``) that may import ``litellm``.

In P4: strict ``json.loads`` + Pydantic validation only — no repair loop (that is P8/P9's
healing layer). Modes: ``live`` (real router call), ``oracle`` (the caller supplies the
correct JSON via ``oracle_json``; still routed through litellm with ``mock_response`` so
fallback/retry wiring is exercised with no network), ``mock`` (a scripted per-prompt-id queue
for unit tests — e.g. an endless non-JSON queue for a repair-exhaustion test).
"""

import importlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generic, Literal, Protocol, TypeVar

import litellm
from litellm.utils import CustomStreamWrapper  # type: ignore[attr-defined]
from pydantic import BaseModel, ConfigDict, ValidationError

from roc.config import ModelsConfig
from roc.domain.ids import canonical_json
from roc.harness.context import RunCtx
from roc.harness.errors import HarnessError
from roc.harness.llm_router import build_router
from roc.harness.prompts import DEFAULT_PROMPTS_DIR, render_prompt


class _SpanFn(Protocol):
    def __call__(self, name: str, **attrs: Any) -> Any: ...


class _AuditEmitFn(Protocol):
    def __call__(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        payload: dict[str, Any],
        actor: str,
        ctx: RunCtx,
        **kwargs: Any,
    ) -> None: ...


def _load_span() -> _SpanFn:
    """``roc.harness.telemetry.span`` once P3 lands; a no-op context manager until then.
    Resolved via ``importlib`` (a string, not a static import) so mypy never has to decide
    whether the not-yet-written module exists."""
    try:
        return importlib.import_module("roc.harness.telemetry").span  # type: ignore[no-any-return]
    except ImportError:  # pragma: no cover - P3 not landed yet in this worktree

        @contextmanager
        def _noop_span(name: str, **attrs: Any) -> Any:
            yield None

        return _noop_span


def _load_audit_emit() -> _AuditEmitFn:
    try:
        return importlib.import_module("roc.harness.audit").emit  # type: ignore[no-any-return]
    except ImportError:  # pragma: no cover - P3 not landed yet in this worktree

        def _noop_emit(
            conn: sqlite3.Connection,
            event_type: str,
            payload: dict[str, Any],
            actor: str,
            ctx: RunCtx,
            **kwargs: Any,
        ) -> None:
            return None

        return _noop_emit


_span: _SpanFn = _load_span()
_audit_emit: _AuditEmitFn = _load_audit_emit()

T = TypeVar("T", bound=BaseModel)


class LLMError(HarnessError):
    """A live/oracle/mock LLM call did not produce a schema-valid structured output."""

    def __init__(self, prompt_id: str, version: str, detail: str) -> None:
        super().__init__(f"{prompt_id}@{version}: {detail}")
        self.prompt_id = prompt_id
        self.version = version


class StructuredResult(BaseModel, Generic[T]):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    data: T
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_s: float
    model_requested: str
    model_served: str
    attempts: int
    prompt_hash: str


def count_tokens(model: str, text: str) -> int:
    result: int = litellm.token_counter(model=model, text=text)
    return result


class LLMGateway:
    def __init__(
        self,
        *,
        llm_mode: Literal["live", "oracle", "mock"],
        healing: bool,
        models: ModelsConfig | None = None,
        mock_responses: dict[str, list[str]] | None = None,
        prompts_dir: Path = DEFAULT_PROMPTS_DIR,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.llm_mode = llm_mode
        self.healing = healing
        self.router = build_router(llm_mode=llm_mode, healing=healing, models=models)
        self.prompts_dir = prompts_dir
        self.conn = conn
        self._mock_queues: dict[str, list[str]] = mock_responses or {}
        self._mock_indices: dict[str, int] = {}

    def count_tokens(self, model: str, text: str) -> int:
        """§9.9.3 step 4: the context builder's token counter.

        A method on the gateway rather than a free function the builder imports, because I1
        keeps every ``litellm`` import inside the gateway modules — the builder gets a
        callable, not a dependency on the tokeniser library.
        """
        return count_tokens(model, text)

    def _next_mock_response(self, prompt_id: str) -> str:
        queue = self._mock_queues.get(prompt_id)
        if not queue:
            raise LLMError(prompt_id, "mock", "no scripted mock response queued for this prompt id")
        index = min(self._mock_indices.get(prompt_id, 0), len(queue) - 1)
        self._mock_indices[prompt_id] = index + 1
        return queue[index]

    def structured(
        self,
        prompt_id: str,
        version: str,
        variables: dict[str, Any],
        schema: type[T],
        *,
        oracle_json: dict[str, Any] | None = None,
        role: Literal["primary", "secondary", "local"] = "primary",
        ctx: RunCtx | None = None,
        context_manifest: dict[str, Any] | None = None,
    ) -> StructuredResult[T]:
        rendered = render_prompt(prompt_id, version, variables, prompts_dir=self.prompts_dir)
        messages = [
            {"role": "system", "content": rendered.system},
            {"role": "user", "content": rendered.user},
        ]
        call_kwargs: dict[str, Any] = {
            "temperature": rendered.model_params.temperature,
            "max_tokens": rendered.model_params.max_tokens,
        }

        if self.llm_mode == "mock":
            call_kwargs["mock_response"] = self._next_mock_response(prompt_id)
        elif self.llm_mode == "oracle":
            if oracle_json is None:
                raise LLMError(prompt_id, version, "oracle mode requires oracle_json")
            call_kwargs["mock_response"] = canonical_json(oracle_json)

        span_attrs: dict[str, Any] = {
            "prompt.id": prompt_id,
            "prompt.version": version,
            "prompt.hash": rendered.prompt_hash,
        }
        if context_manifest is not None:
            # §9.9.3 step 5: the manifest travels with the call it shaped. Span attributes are
            # primitives, so it goes on as canonical JSON plus the two numbers worth querying.
            span_attrs["roc.context.manifest"] = canonical_json(context_manifest)
            span_attrs["roc.context.tokens"] = int(context_manifest.get("total_tokens", 0))
            span_attrs["roc.context.budget_tokens"] = int(context_manifest.get("budget_tokens", 0))

        started = time.monotonic()
        with _span("llm.call", **span_attrs):
            response = self.router.completion(model=role, messages=messages, **call_kwargs)
        latency_s = time.monotonic() - started

        if isinstance(response, CustomStreamWrapper):
            raise LLMError(prompt_id, version, "router returned a stream, not a completion")
        raw_content = response.choices[0].message.content
        if raw_content is None:
            raise LLMError(prompt_id, version, "response content is empty")
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError as exc:
            raise LLMError(prompt_id, version, f"response is not valid JSON: {exc}") from exc
        try:
            data = schema.model_validate(parsed)
        except ValidationError as exc:
            raise LLMError(
                prompt_id, version, f"response does not match {schema.__name__}: {exc}"
            ) from exc

        try:
            cost = float(litellm.completion_cost(completion_response=response))
        except Exception:
            cost = 0.0
        usage = getattr(response, "usage", None)

        if self.conn is not None and ctx is not None:
            _audit_emit(
                self.conn,
                "llm_called",
                {
                    "prompt_id": prompt_id,
                    "prompt_version": version,
                    "prompt_hash": rendered.prompt_hash,
                    "model_requested": role,
                    "model_served": getattr(response, "model", role),
                    "context_manifest": context_manifest,
                },
                "agent",
                ctx,
            )

        return StructuredResult[T](
            data=data,
            tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
            tokens_out=getattr(usage, "completion_tokens", 0) or 0,
            cost_usd=cost,
            latency_s=latency_s,
            model_requested=role,
            model_served=str(getattr(response, "model", role)),
            attempts=1,
            prompt_hash=rendered.prompt_hash,
        )
