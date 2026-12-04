.PHONY: setup doctor fmt lint typecheck test test-fast test-crash check phoenix demo demo-safe demo-oracle \
        eval-oracle eval eval-prompts gate report serve console-dev console-build
setup:        ; uv sync --all-groups && uv run roc doctor --warm-cache
doctor:       ; uv run roc doctor
fmt:          ; uv run ruff format src tests && uv run ruff check --fix src tests
lint:         ; uv run ruff check src tests && uv run ruff format --check src tests
typecheck:    ; uv run mypy src
test-fast:    ; uv run pytest -m "not crash and not llm and not slow" -q
test-crash:   ; mkdir -p var/reports && uv run pytest -m crash -q --junitxml=var/reports/crash-junit.xml
test:         ; uv run pytest -m "not llm" -q
check: lint typecheck test-fast
phoenix:      ; docker compose up -d phoenix
demo:         ; uv run roc demo --faults demo-f30 --approver human
demo-safe:    ; uv run roc demo --faults worked-example --approver human
demo-oracle:  ; ROC_LLM_MODE=oracle uv run roc demo --faults worked-example --approver auto
eval-oracle:  ; ROC_LLM_MODE=oracle uv run roc eval matrix --faults none,f30 --healing on,off --seed 42 --run-set oracle
eval:         ; uv run roc eval matrix --faults none,f30 --healing on,off --seed 42 --repeats 1
eval-prompts: ; uv run roc eval prompts --sets v1,v2 --faults f30 --healing on --seed 42
gate:         ; uv run roc eval gate --run-set latest
report:       ; uv run roc eval report --run-set latest
serve:        ; uv run roc serve --host 127.0.0.1 --port 8000
console-dev:  ; npm --prefix console run dev
console-build:; npm --prefix console ci && npm --prefix console run build
