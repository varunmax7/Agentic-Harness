"""The LLM gateway (§P4.4, healing per §9.11.4/§9.11.5/§9.11.7). Invariant I1: this is the
*only* module (besides ``llm_router.py``) that may import ``litellm``.

Fault injection (§9.6): one ``decide_llm`` draw per logical ``structured()`` call (primary role
only) -- ``LLM_OUTAGE`` sets ``mock_testing_fallbacks=True`` so the router fails the primary
and falls back (healing on) or raises (healing off, since its router has no fallbacks);
``LLM_MALFORMED`` corrupts the response text before parsing.

Repair pipeline (§9.11.4), healing on: strict parse -> deterministic fix (`healing/repair.py`)
-> semantic validators (caller-supplied) -> re-ask (<= ``max_reasks``, with the validation
errors) -> secondary model once -> :class:`RepairExhausted`. Healing off: strict parse only.
"""

import json
import time
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar

import litellm
from litellm.utils import CustomStreamWrapper  # type: ignore[attr-defined]
from pydantic import BaseModel, ConfigDict, ValidationError

from roc.config import HealingSpec, ModelsConfig
from roc.domain.enums import FaultType, HealingEventType
from roc.domain.ids import canonical_json, new_event_id
from roc.harness import audit, telemetry
from roc.harness.context import RunCtx
from roc.harness.db import HarnessConn
from roc.harness.errors import HarnessError
from roc.harness.healing.corrupt import corrupt_llm_content
from roc.harness.healing.repair import deterministic_fix
from roc.harness.llm_router import build_router
from roc.harness.prompts import DEFAULT_PROMPTS_DIR, render_prompt
from roc.mockenv.faults import NO_FAULT, FaultDecision, FaultInjector

T = TypeVar("T", bound=BaseModel)

MAX_SECONDARY_ATTEMPTS = 1


class LLMError(HarnessError):
    """A live/oracle/mock LLM call did not produce a schema-valid structured output."""

    def __init__(self, prompt_id: str, version: str, detail: str) -> None:
        super().__init__(f"{prompt_id}@{version}: {detail}")
        self.prompt_id = prompt_id
        self.version = version


class RepairExhausted(HarnessError):
    """§9.11.4 step 6: strict parse, the deterministic fix, every re-ask and the secondary
    model all failed to produce a schema-valid output."""

    def __init__(self, prompt_id: str, version: str, detail: str) -> None:
        super().__init__(f"{prompt_id}@{version}: repair exhausted: {detail}")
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


def _usage_and_cost(response: Any) -> tuple[int, int, float]:
    usage = getattr(response, "usage", None)
    try:
        cost = float(litellm.completion_cost(completion_response=response))
    except Exception:
        cost = 0.0
    return (
        getattr(usage, "prompt_tokens", 0) or 0,
        getattr(usage, "completion_tokens", 0) or 0,
        cost,
    )


class LLMGateway:
    def __init__(
        self,
        *,
        llm_mode: Literal["live", "oracle", "mock"],
        healing: bool,
        models: ModelsConfig | None = None,
        healing_cfg: HealingSpec | None = None,
        mock_responses: dict[str, list[str]] | None = None,
        prompts_dir: Path = DEFAULT_PROMPTS_DIR,
        conn: HarnessConn | None = None,
        fault_injector: FaultInjector | None = None,
        run_key: str = "",
        next_call_index: Any = None,
    ) -> None:
        self.llm_mode = llm_mode
        self.healing = healing
        self.healing_cfg = healing_cfg
        self.router = build_router(llm_mode=llm_mode, healing=healing, models=models)
        self.prompts_dir = prompts_dir
        self.conn = conn
        self.fault_injector = fault_injector
        self.run_key = run_key
        self._next_call_index = next_call_index
        self._local_call_indices: dict[str, int] = {}
        self._mock_queues: dict[str, list[str]] = mock_responses or {}
        self._mock_indices: dict[str, int] = {}
        self.healing_events: list[dict[str, Any]] = []

    def drain_healing_events(self) -> list[dict[str, Any]]:
        events, self.healing_events = self.healing_events, []
        return events

    def _emit_healing_event(self, event_type: HealingEventType, target: str, detail: str) -> None:
        """Record a repair/fallback for the node to drain, and mark it on the `llm.call` span.

        §9.12.2: healing is a span event on the relevant span — which is why §9.12.5's
        screenshot #2 can point at a `REPAIR_REASK` event inside `diagnose`'s `llm.call`.
        Unlike the executor's tool-side healing this emits no audit row (see PROGRESS.md's
        open issue on `runs.jsonl`'s repairs/fallbacks counters).
        """
        self.healing_events.append({"type": event_type.value, "target": target, "detail": detail})
        telemetry.add_event(event_type.value, target=target, detail=detail)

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

    def _call_index(self, target: str) -> int:
        if self._next_call_index is not None:
            return int(self._next_call_index(target))
        index = self._local_call_indices.get(target, -1) + 1
        self._local_call_indices[target] = index
        return index

    def _decide(self, prompt_id: str, role: str) -> FaultDecision:
        if self.fault_injector is None or role != "primary":
            return NO_FAULT
        call_index = self._call_index(f"llm:{prompt_id}")
        return self.fault_injector.decide_llm(
            run_key=self.run_key, prompt_id=prompt_id, call_index=call_index
        )

    def _complete(
        self,
        role: str,
        messages: list[dict[str, str]],
        call_kwargs: dict[str, Any],
        *,
        prompt_id: str,
        version: str,
    ) -> Any:
        """Routes through litellm; any provider/router error (forced outage with no fallback
        configured, a real network failure, …) becomes an `LLMError` — a `HarnessError` the
        node wrapper's I4-compliant `except HarnessError` can actually catch, instead of an
        arbitrary litellm exception unwinding the whole graph."""
        try:
            response = self.router.completion(model=role, messages=messages, **call_kwargs)
        except HarnessError:
            raise
        except Exception as exc:
            raise LLMError(prompt_id, version, f"router call failed: {exc}") from exc
        if isinstance(response, CustomStreamWrapper):
            raise LLMError(prompt_id, version, "router returned a stream, not a completion")
        return response

    def _content_of(self, prompt_id: str, version: str, response: Any) -> str:
        raw_content = response.choices[0].message.content
        if raw_content is None:
            raise LLMError(prompt_id, version, "response content is empty")
        return str(raw_content)

    def _try_parse(
        self,
        content: str,
        schema: type[T],
        semantic_validators: list[Any] | None,
    ) -> tuple[T | None, dict[str, Any] | None, list[str]]:
        """Strict parse, falling back to the deterministic fix. Returns
        ``(validated_model_or_None, parsed_dict_or_None, errors)``."""
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            if self.healing and self.healing_cfg and self.healing_cfg.repair.deterministic_fix:
                fixed = deterministic_fix(content)
                if fixed is not None:
                    return self._validate(fixed, schema, semantic_validators)
            return None, None, [f"response is not valid JSON: {exc}"]
        return self._validate(parsed, schema, semantic_validators)

    def _validate(
        self, parsed: Any, schema: type[T], semantic_validators: list[Any] | None
    ) -> tuple[T | None, dict[str, Any] | None, list[str]]:
        if not isinstance(parsed, dict):
            return None, None, [f"response is not a JSON object: {type(parsed).__name__}"]
        try:
            data = schema.model_validate(parsed)
        except ValidationError as exc:
            return None, parsed, [str(exc)]
        errors: list[str] = []
        for validator in semantic_validators or []:
            errors.extend(validator(parsed))
        if errors:
            return None, parsed, errors
        return data, parsed, []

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
        semantic_validators: list[Any] | None = None,
    ) -> StructuredResult[T]:
        rendered = render_prompt(prompt_id, version, variables, prompts_dir=self.prompts_dir)
        messages: list[dict[str, str]] = [
            {"role": "system", "content": rendered.system},
            {"role": "user", "content": rendered.user},
        ]
        base_kwargs: dict[str, Any] = {
            "temperature": rendered.model_params.temperature,
            "max_tokens": rendered.model_params.max_tokens,
        }
        if self.llm_mode == "mock":
            base_kwargs["mock_response"] = self._next_mock_response(prompt_id)
        elif self.llm_mode == "oracle":
            if oracle_json is None:
                raise LLMError(prompt_id, version, "oracle mode requires oracle_json")
            base_kwargs["mock_response"] = canonical_json(oracle_json)

        decision = self._decide(prompt_id, role)
        call_kwargs = dict(base_kwargs)
        fallback_enabled = self.healing_cfg is None or self.healing_cfg.fallback.enabled
        if decision.fault is FaultType.LLM_OUTAGE and fallback_enabled:
            call_kwargs["mock_testing_fallbacks"] = True

        event_id = new_event_id("llm_called")
        span_attrs: dict[str, Any] = {
            "roc.event_id": event_id,
            "roc.prompt.id": prompt_id,
            "roc.prompt.version": version,
            "roc.prompt.hash": rendered.prompt_hash,
            "roc.model.requested": role,
        }
        if context_manifest is not None:
            # §9.9.3 step 5: the manifest travels with the call it shaped. Span attributes are
            # primitives, so it goes on as canonical JSON plus the two numbers worth querying.
            span_attrs["roc.context.manifest"] = canonical_json(context_manifest)
            span_attrs["roc.context.tokens"] = int(context_manifest.get("total_tokens", 0))
            span_attrs["roc.context.budget_tokens"] = int(context_manifest.get("budget_tokens", 0))

        started = time.monotonic()
        # One `llm.call` span per logical call, §9.12.2: it spans the completion *and* the
        # repair ladder (whose steps are span events on it, §9.11.4) and ends right after the
        # `llm_called` audit event it carries the event_id of — so a repaired or fallen-back
        # call is one traceable unit, not a span plus three untraced re-asks.
        with telemetry.span("llm.call", **span_attrs) as call_span:
            response = self._complete(
                role, messages, call_kwargs, prompt_id=prompt_id, version=version
            )
            raw_content = self._content_of(prompt_id, version, response)
            if decision.fault is FaultType.LLM_MALFORMED and decision.variant:
                raw_content = corrupt_llm_content(raw_content, decision.variant)

            model_requested = role
            model_served = str(getattr(response, "model", role))
            # Tied to the known fault decision, not a model-name comparison: in oracle/mock mode
            # `model_served` never literally equals the role alias ("oracle-primary" != "primary")
            # even with no fallback at all, so comparing names would flag every single call.
            fell_back = role == "primary" and decision.fault is FaultType.LLM_OUTAGE
            if fell_back:
                self._emit_healing_event(
                    HealingEventType.FALLBACK,
                    f"llm:{prompt_id}",
                    f"forced primary outage served by {model_served}",
                )
            call_span.set_attribute("roc.model.served", model_served)
            call_span.set_attribute("roc.fallback", fell_back)

            tokens_in, tokens_out, cost = _usage_and_cost(response)
            attempts = 1
            data, parsed, errors = self._try_parse(raw_content, schema, semantic_validators)

            if data is None and self.healing and self.healing_cfg is not None:
                data, attempts, tokens_in, tokens_out, cost, errors = self._repair(
                    prompt_id=prompt_id,
                    version=version,
                    schema=schema,
                    messages=messages,
                    call_kwargs=base_kwargs,
                    role=role,
                    errors=errors,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    cost=cost,
                    attempts=attempts,
                    semantic_validators=semantic_validators,
                )

            latency_s = time.monotonic() - started
            call_span.set_attribute("roc.repair.steps", attempts - 1)
            call_span.set_attribute("roc.cost_usd", cost)
            if data is None:
                detail = "; ".join(errors) or "no usable response"
                if self.healing and self.healing_cfg is not None:
                    raise RepairExhausted(prompt_id, version, detail)
                raise LLMError(prompt_id, version, detail)

            if self.conn is not None and ctx is not None:
                audit.emit(
                    self.conn,
                    "llm_called",
                    {
                        "prompt_id": prompt_id,
                        "prompt_version": version,
                        "prompt_hash": rendered.prompt_hash,
                        "model_requested": model_requested,
                        "model_served": model_served,
                        "attempts": attempts,
                        "context_manifest": context_manifest,
                    },
                    "agent",
                    ctx,
                    event_id=event_id,
                )

        return StructuredResult[T](
            data=data,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            latency_s=latency_s,
            model_requested=model_requested,
            model_served=model_served,
            attempts=attempts,
            prompt_hash=rendered.prompt_hash,
        )

    def _repair(
        self,
        *,
        prompt_id: str,
        version: str,
        schema: type[T],
        messages: list[dict[str, str]],
        call_kwargs: dict[str, Any],
        role: Literal["primary", "secondary", "local"],
        errors: list[str],
        tokens_in: int,
        tokens_out: int,
        cost: float,
        attempts: int,
        semantic_validators: list[Any] | None,
    ) -> tuple[T | None, int, int, int, float, list[str]]:
        """§9.11.4 steps 4-5: re-ask (<= max_reasks) then one secondary-model attempt."""
        cfg = self.healing_cfg
        assert cfg is not None
        conversation = list(messages)
        data: T | None = None

        for _ in range(cfg.repair.max_reasks):
            last_answer = call_kwargs.get("mock_response", "")
            conversation.append(
                {"role": "assistant", "content": str(last_answer) or "(no content)"}
            )
            conversation.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous output was invalid: {'; '.join(errors)[:500]}. "
                        "Return only a JSON object that matches the schema."
                    ),
                }
            )
            self._emit_healing_event(
                HealingEventType.REPAIR_REASK, f"llm:{prompt_id}", "; ".join(errors)[:300]
            )
            if self.llm_mode == "mock":
                # The scripted queue models a *different* answer per attempt (e.g. an endless
                # non-JSON queue); oracle/live calls intentionally reuse the same mock_response
                # / real completion so a re-ask can actually recover the right answer.
                call_kwargs = {**call_kwargs, "mock_response": self._next_mock_response(prompt_id)}
            response = self._complete(
                role, conversation, call_kwargs, prompt_id=prompt_id, version=version
            )
            content = self._content_of(prompt_id, version, response)
            ti, to, c = _usage_and_cost(response)
            tokens_in, tokens_out, cost = tokens_in + ti, tokens_out + to, cost + c
            attempts += 1
            data, _, errors = self._try_parse(content, schema, semantic_validators)
            if data is not None:
                return data, attempts, tokens_in, tokens_out, cost, []

        if cfg.repair.secondary_model_last_resort and role == "primary":
            self._emit_healing_event(
                HealingEventType.REPAIR_SECONDARY, f"llm:{prompt_id}", "trying secondary model"
            )
            if self.llm_mode == "mock":
                call_kwargs = {**call_kwargs, "mock_response": self._next_mock_response(prompt_id)}
            response = self._complete(
                "secondary", conversation, call_kwargs, prompt_id=prompt_id, version=version
            )
            content = self._content_of(prompt_id, version, response)
            ti, to, c = _usage_and_cost(response)
            tokens_in, tokens_out, cost = tokens_in + ti, tokens_out + to, cost + c
            attempts += 1
            data, _, errors = self._try_parse(content, schema, semantic_validators)

        return data, attempts, tokens_in, tokens_out, cost, errors
