#!/usr/bin/env bash
f=$(jq -r '.tool_input.file_path // empty')
case "$f" in
  */data/scenarios/*|*/data/runbooks/*|*/data/memory_seed/*)
    if [ -f "$CLAUDE_PROJECT_DIR/data/.frozen" ] && [ "${ROC_UNFREEZE:-0}" != "1" ]; then
      echo "BLOCKED: $f is frozen ground truth (data/.frozen). Ask the user; do not work around this." >&2
      exit 2
    fi ;;
esac
exit 0
