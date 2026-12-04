#!/usr/bin/env bash
f=$(jq -r '.tool_input.file_path // empty')
case "$f" in
  *.py) uv run ruff format "$f" >/dev/null 2>&1; uv run ruff check --fix "$f" >/dev/null 2>&1 ;;
esac
exit 0
