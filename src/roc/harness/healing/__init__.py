"""Self-healing mechanisms (implementation.md §9.11): tool retry/back-off (`retry.py`), the
per-(run, tool) circuit breaker (`breaker.py`), and the LLM output repair pipeline
(`repair.py`). Wired in by `roc.harness.executor` (tool layer) and `roc.harness.llm` (LLM
layer); never called directly by graph nodes.
"""
