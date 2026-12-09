"""Deterministic half of the LLM output repair pipeline (implementation.md §9.11.4 step 2):
strip prose/code-fences around a JSON object, then hand it to `json_repair` for trailing
commas, single quotes and unclosed brackets. Steps 1 (strict parse), 3 (semantic validators),
4-5 (re-ask / secondary model) and 6 (`RepairExhausted`) live in `roc.harness.llm` — they need
the gateway's router and prompt-rendering, which would make this module a layering violation.
"""

import json
from json import JSONDecodeError
from typing import Any

from json_repair import repair_json


def extract_json_object(text: str) -> str:
    """The first balanced ``{...}`` in ``text`` (strips prose and ```json fences), or ``text``
    unchanged if no ``{`` is found at all."""
    start = text.find("{")
    if start == -1:
        return text
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]  # unbalanced (e.g. truncated) -- handed to json_repair as-is


def deterministic_fix(text: str) -> dict[str, Any] | None:
    """Strip fences/prose, then `json_repair`. Returns ``None`` if the result still isn't a
    JSON object (never raises -- this is a best-effort step, not a validator)."""
    candidate = extract_json_object(text)
    try:
        repaired = repair_json(candidate)
        parsed = json.loads(repaired)
    except (JSONDecodeError, ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None
