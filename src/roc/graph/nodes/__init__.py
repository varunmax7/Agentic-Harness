"""Graph node implementations (implementation.md §9.7.3's node contract table, P5.3/P5.4).

Each node is a plain function `(state, deps) -> dict` — thin, delegates to `HarnessDeps`
services, never called directly except through `make_node(deps)` (`roc/graph/deps.py`), which
supplies the span/status/budget/error machinery (I14: nodes are thin and delegate to services).
"""
