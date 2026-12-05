from collections.abc import Iterator
from pathlib import Path

import pytest
from langgraph.graph import END

from roc.domain.enums import IncidentStatus
from roc.graph.build import EDGES, ENTRY_POINT, NODE_STATUSES, build_graph, draw_mermaid
from roc.graph.deps import HarnessDeps, build_deps
from roc.graph.state import ALLOWED_TRANSITIONS
from roc.runtime.runner import make_run_config

# §9.7.2's "Declared node statuses" line, written out independently of build.py.
DECLARED_STATUSES = {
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


@pytest.fixture
def deps(tmp_path: Path) -> Iterator[HarnessDeps]:
    built = build_deps(make_run_config("S01", llm_mode="oracle"), var_dir=tmp_path)
    yield built
    built.close()


def test_every_node_in_the_contract_table_is_wired(deps: HarnessDeps) -> None:
    compiled = build_graph(deps).compile()
    nodes = set(compiled.get_graph().nodes) - {"__start__", "__end__"}
    assert nodes == set(DECLARED_STATUSES)


def test_declared_node_statuses_match_the_spec(deps: HarnessDeps) -> None:
    assert NODE_STATUSES == DECLARED_STATUSES


def test_entry_point_is_intake(deps: HarnessDeps) -> None:
    compiled = build_graph(deps).compile()
    starts = [e.target for e in compiled.get_graph().edges if e.source == "__start__"]
    assert starts == [ENTRY_POINT] == ["intake"]


def test_every_node_has_a_routing_function(deps: HarnessDeps) -> None:
    assert set(EDGES) == set(DECLARED_STATUSES)


def test_every_routing_target_is_a_real_node() -> None:
    for node, (_, targets) in EDGES.items():
        for target in targets:
            assert target in DECLARED_STATUSES or target == END, f"{node} -> {target}"


def test_every_wired_edge_is_a_legal_status_transition() -> None:
    """A graph edge whose status transition the state machine forbids would dead-end at runtime."""
    for source, (_, targets) in EDGES.items():
        for target in targets:
            if target == END:
                continue
            allowed = ALLOWED_TRANSITIONS[NODE_STATUSES[source]]
            assert NODE_STATUSES[target] in allowed, f"{source} -> {target} is not an allowed edge"


def test_terminal_nodes_route_to_end() -> None:
    assert EDGES["write_report"][1] == (END,)
    assert EDGES["fail"][1] == (END,)


def test_build_graph_is_uncompiled_so_the_runner_picks_the_checkpointer(deps: HarnessDeps) -> None:
    builder = build_graph(deps)
    assert hasattr(builder, "compile"), "P6.1 swaps SqliteSaver in at compile time"


def test_draw_mermaid_renders_every_node(deps: HarnessDeps) -> None:
    mermaid = draw_mermaid(deps)
    assert "graph TD;" in mermaid
    for node in DECLARED_STATUSES:
        assert node in mermaid
