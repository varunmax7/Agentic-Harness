"""Tracing setup (implementation.md §9.12.1).

Modes: "off" (a NoOpTracer, nothing written anywhere), "jsonl" (a real OTel SDK
TracerProvider writing one JSON line per finished span to `traces/<roc.run_id>.jsonl`),
"phoenix" (the same JSONL export, plus a live Phoenix exporter and LangChain/LiteLLM
instrumentation). `span()`/`run_span()`/`flush()` are module-level per the spec, mirroring
OpenTelemetry's own global-tracer-provider convention — the one accepted exception to
CLAUDE.md's "no global mutable state" (tracing is inherently process-wide).
"""

import contextvars
import json
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace import Span as SdkSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Span as ApiSpan
from opentelemetry.trace import Tracer

from roc.settings import RocSettings

_run_ctx: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "roc_run_ctx", default=None
)
_tracer: Tracer | None = None
_provider: TracerProvider | None = None
_global_provider_set = False


class JsonlSpanExporter(SpanExporter):
    """Appends one JSON line per finished span to `<traces_dir>/<roc.run_id>.jsonl`.

    Opens each file in append mode, so a resumed process adds to the same file (§9.12.1).
    """

    def __init__(self, traces_dir: Path) -> None:
        self._traces_dir = traces_dir

    def export(self, spans: Any) -> SpanExportResult:
        self._traces_dir.mkdir(parents=True, exist_ok=True)
        by_run: dict[str, list[str]] = {}
        for sp in spans:
            run_id = (sp.attributes or {}).get("roc.run_id", "unknown")
            by_run.setdefault(str(run_id), []).append(json.dumps(_span_to_dict(sp), sort_keys=True))
        for run_id, lines in by_run.items():
            with (self._traces_dir / f"{run_id}.jsonl").open("a", encoding="utf-8") as fh:
                for line in lines:
                    fh.write(line + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def _span_to_dict(sp: ReadableSpan) -> dict[str, Any]:
    ctx = sp.get_span_context()
    return {
        "name": sp.name,
        "trace_id": format(ctx.trace_id, "032x") if ctx is not None else None,
        "span_id": format(ctx.span_id, "016x") if ctx is not None else None,
        "start_time": sp.start_time,
        "end_time": sp.end_time,
        "attributes": dict(sp.attributes or {}),
        # Healing and escalation are span *events* (§9.12.2), so a JSONL trace that dropped
        # them would not be the same record Phoenix shows for the same run.
        "events": [
            {"name": ev.name, "attributes": dict(ev.attributes or {}), "timestamp": ev.timestamp}
            for ev in sp.events
        ],
        "status": sp.status.status_code.name if sp.status is not None else None,
    }


class RunAttributeSpanProcessor(SpanProcessor):
    """Stamps roc.run_id / roc.thread_id from the contextvar onto every span at on_start.

    Children can end before the root span does, so routing cannot wait for the root to
    stamp them — each span reads the contextvar itself as it starts (§9.12.1).
    """

    def on_start(self, span: SdkSpan, parent_context: Any = None) -> None:
        ctx = _run_ctx.get() or {}
        for key in ("roc.run_id", "roc.thread_id"):
            if key in ctx:
                span.set_attribute(key, ctx[key])

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def init_tracing(settings: RocSettings, project: str = "roc") -> Tracer:
    """Build the tracer provider for `settings.tracing` and make it the one `span()` uses.

    Called once per runner invocation, so a process that drives many runs (the eval matrix,
    80 of them) calls it many times with different traces directories. OpenTelemetry's
    *global* provider can only be registered once — later calls are refused with a warning —
    so it is set the first time and skipped after that; `span()` goes through the module
    tracer, which always points at the provider built here.
    """
    global _tracer, _provider, _global_provider_set

    if settings.tracing == "off":
        _provider = None
        _tracer = trace.NoOpTracer()
        return _tracer

    provider = TracerProvider(resource=Resource.create({"service.name": project}))
    provider.add_span_processor(RunAttributeSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(settings.var_dir / "traces")))

    if settings.tracing == "phoenix":
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from openinference.instrumentation.litellm import LiteLLMInstrumentor
        from phoenix.otel import register

        phoenix_provider = register(
            project_name=project,
            endpoint=settings.phoenix_endpoint,
            batch=True,
            set_global_tracer_provider=False,
        )
        LangChainInstrumentor().instrument(tracer_provider=phoenix_provider)
        LiteLLMInstrumentor().instrument(tracer_provider=phoenix_provider)
        phoenix_provider.add_span_processor(RunAttributeSpanProcessor())
        phoenix_provider.add_span_processor(
            SimpleSpanProcessor(JsonlSpanExporter(settings.var_dir / "traces"))
        )
        provider = phoenix_provider

    if not _global_provider_set:
        trace.set_tracer_provider(provider)
        _global_provider_set = True
    _provider = provider
    _tracer = provider.get_tracer("roc")
    return _tracer


def _current_tracer() -> Tracer:
    global _tracer
    if _tracer is None:
        _tracer = trace.get_tracer("roc")
    return _tracer


@contextmanager
def span(name: str, **attrs: Any) -> Iterator[ApiSpan]:
    """A span, with `attrs` set immediately so they're present even if the body raises.

    Attributes whose value is None are skipped: OTel rejects them, and "unset" is what a
    missing attribute already means (`roc.cell` outside an eval run, for instance).
    """
    with _current_tracer().start_as_current_span(name) as sp:
        for key, value in attrs.items():
            if value is not None:
                sp.set_attribute(key, value)
        yield sp


def annotate(**attrs: Any) -> None:
    """Set attributes on whatever span is current — for a fact only known mid-span.

    The §9.12.2 carrier for an audit event is sometimes a span the emitting code does not
    hold (the `escalated` event belongs to its `node.escalate` span), so this is how that
    span gets its `roc.event_id`. A no-op when nothing is recording.
    """
    sp = trace.get_current_span()
    for key, value in attrs.items():
        if value is not None:
            sp.set_attribute(key, value)


def add_event(name: str, **attrs: Any) -> None:
    """Add a span event to the current span (§9.12.2: healing and escalation are span events).

    Swallows every exception: a trace that cannot be written must never take a run down with
    it — the audit log, not the trace, is the record of what happened.
    """
    with suppress(Exception):  # pragma: no cover - tracing must never break a run
        trace.get_current_span().add_event(name, {k: v for k, v in attrs.items() if v is not None})


def current_ids() -> tuple[str | None, str | None]:
    """`(trace_id, span_id)` of the current span as OTel's 32/16-char hex, else `(None, None)`.

    I11's second clause — every traceable audit event carries `trace_id`/`span_id` — needs the
    ids of the span the event was emitted inside. Now that each such event is emitted inside
    its own §9.12.2 span, that is exactly the current span, so `audit.emit` reads them from
    here rather than every call site having to thread them onto its `RunCtx`. Same hex format
    `JsonlSpanExporter` writes, so an audit row joins to its span by id in either direction.
    """
    span_context = trace.get_current_span().get_span_context()
    if span_context is None or not span_context.is_valid:
        return None, None
    return format(span_context.trace_id, "032x"), format(span_context.span_id, "016x")


@contextmanager
def run_span(run_cfg: Any) -> Iterator[ApiSpan]:
    """The root `incident.run` span for one runner invocation; stamps the run/thread contextvar."""
    from openinference.instrumentation import using_session

    token = _run_ctx.set({"roc.run_id": run_cfg.run_id, "roc.thread_id": run_cfg.thread_id})
    try:
        with (
            using_session(run_cfg.thread_id),
            span(
                "incident.run",
                **{
                    "roc.run_id": run_cfg.run_id,
                    "roc.thread_id": run_cfg.thread_id,
                    "roc.incident_id": run_cfg.incident_id,
                    "roc.scenario_id": run_cfg.scenario_id,
                    "roc.fault_profile": run_cfg.fault_profile,
                    "roc.healing": run_cfg.healing,
                    "roc.prompt_set": run_cfg.prompt_set,
                    "roc.seed": run_cfg.seed,
                    # None outside an eval matrix run; `span()` then leaves it unset, which is
                    # what §9.12.5's "filter the trace list by roc.cell" wants it to mean.
                    "roc.cell": run_cfg.cell,
                    "roc.run_set_id": run_cfg.run_set_id,
                    "session.id": run_cfg.thread_id,
                },
            ) as sp,
        ):
            yield sp
    finally:
        _run_ctx.reset(token)


def flush() -> None:
    """Force-flush the current provider. Call at run end and before crash_point exits."""
    if _provider is not None:
        _provider.force_flush()
