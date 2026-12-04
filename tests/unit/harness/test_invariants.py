"""I1/I6 AST scans (implementation.md §6, P3.6 gate).

I1's real guarantee — that no code path reaches a tool except through the executor's
public call_read/execute_write/notify API — can't be fully checked by AST alone before
P5's graph nodes exist and actually call `deps.executor.*`. What CAN be checked now, and
should never regress, is that the raw plumbing the executor wraps (`self.runner(...)`,
the injected ToolRunner callback) is only invoked from inside executor.py itself.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "roc"


def _iter_py_files():
    yield from SRC.rglob("*.py")


def test_i6_no_time_sleep_in_src():
    violations = []
    for path in _iter_py_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sleep"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "time"
            ):
                violations.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert violations == [], f"time.sleep found outside SimClock: {violations}"


def test_i1_runner_invoked_only_inside_executor():
    violations = []
    for path in _iter_py_files():
        if path.name == "executor.py" and path.parent.name == "harness":
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "runner"
            ):
                violations.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert violations == [], f"ToolRunner invoked outside roc.harness.executor: {violations}"
