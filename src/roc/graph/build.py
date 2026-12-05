"""Graph assembly (implementation.md §P5.5, §9.7.2's declared node statuses).

`build_graph(deps)` returns an *uncompiled* `StateGraph`: the runner compiles it with whatever
checkpointer it wants (an in-memory saver in P5.6, SQLite from P6.1). Everything the nodes
need is closed over in `deps` — nothing goes into the state or LangGraph's `configurable`.

Every edge is a conditional edge driven by a pure function from `roc/graph/routing.py`, so the
§9.7.4 table is expressed in exactly one place and the path maps double as the labels in
`docs/graph.mmd`.
"""

from collections.abc import Callable
from typing import Any

from langgraph.graph import END, StateGraph

from roc.domain.enums import IncidentStatus
from roc.graph import routing
from roc.graph.deps import HarnessDeps, make_node
from roc.graph.nodes.approval import approval_gate
from roc.graph.nodes.diagnose import diagnose
from roc.graph.nodes.evidence import gather_evidence, recall_memory
from roc.graph.nodes.execute import execute, verify
from roc.graph.nodes.intake import intake
from roc.graph.nodes.outcome import escalate, fail, write_report
from roc.graph.nodes.plan import plan, validate_plan
from roc.graph.state import IncidentState

RouteFn = Callable[[IncidentState, Any], str]

NODE_STATUSES: dict[str, IncidentStatus] = {
    "intake": IncidentStatus.TRIAGING,
    "gather_evidence": IncidentStatus.TRIAGING,
    "recall_memory": IncidentStatus.TRIAGING,
    "diagnose": IncidentStatus.DIAGNOSING,
    "plan": IncidentStatus.PLANNING,
    "validate_plan": IncidentStatus.PLANNING,
    "approval_gate": IncidentStatus.AWAITING_APPROVAL,
    "execute": IncidentStatus.EXECUTING,
    "verify": IncidentStatus.VERIFYING,
    "escalate": IncidentStatus.REPORTING,
    "write_report": IncidentStatus.REPORTING,
    "fail": IncidentStatus.FAILED,
}

# node -> (routing function, the nodes it can route to)
EDGES: dict[str, tuple[RouteFn, tuple[str, ...]]] = {
    "intake": (routing.after_intake, ("gather_evidence", "fail")),
    "gather_evidence": (routing.after_gather_evidence, ("recall_memory", "escalate", "fail")),
    "recall_memory": (routing.after_recall_memory, ("diagnose", "escalate", "fail")),
    "diagnose": (routing.after_diagnose, ("plan", "escalate", "fail")),
    "plan": (routing.after_plan, ("validate_plan", "escalate", "fail")),
    "validate_plan": (routing.after_validate_plan, ("approval_gate", "plan", "escalate", "fail")),
    "approval_gate": (routing.after_approval_gate, ("execute", "plan", "escalate", "fail")),
    "execute": (routing.after_execute, ("verify", "escalate", "fail")),
    "verify": (routing.after_verify, ("write_report", "gather_evidence", "escalate", "fail")),
    "escalate": (routing.after_escalate, ("write_report",)),
    "write_report": (routing.after_write_report, (END,)),
    "fail": (routing.after_fail, (END,)),
}

ENTRY_POINT = "intake"

# StateGraph is generic over (StateT, ContextT, InputT, OutputT); ROC uses one TypedDict for
# state, input and output, and carries no LangGraph runtime context (deps travel by closure).
IncidentGraph = StateGraph[IncidentState, None, IncidentState, IncidentState]


def build_graph(deps: HarnessDeps) -> IncidentGraph:
    node = make_node(deps)
    node_fns = {
        "intake": intake,
        "gather_evidence": gather_evidence,
        "recall_memory": recall_memory,
        "diagnose": diagnose,
        "plan": plan,
        "validate_plan": validate_plan,
        "approval_gate": approval_gate,
        "execute": execute,
        "verify": verify,
        "escalate": escalate,
        "write_report": write_report,
        "fail": fail,
    }

    builder: IncidentGraph = StateGraph(IncidentState)
    for name, fn in node_fns.items():
        builder.add_node(name, node(name, NODE_STATUSES[name])(fn))

    builder.set_entry_point(ENTRY_POINT)
    for name, (route_fn, targets) in EDGES.items():
        builder.add_conditional_edges(
            name,
            _bind(route_fn, deps),
            {target: target for target in targets},
        )
    return builder


def _bind(route_fn: RouteFn, deps: HarnessDeps) -> Callable[[IncidentState], str]:
    """LangGraph calls a router with the state alone; the §9.7.4 functions also take config."""

    def route(state: IncidentState) -> str:
        return route_fn(state, deps.config)

    return route


def draw_mermaid(deps: HarnessDeps) -> str:
    return str(build_graph(deps).compile().get_graph().draw_mermaid())
