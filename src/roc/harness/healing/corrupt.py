"""Turns a well-formed JSON response into one of the §9.6.3 ``LLM_MALFORMED`` variants.

Schema-agnostic (the gateway handles any Pydantic model): the enum/reference variants mutate
whatever string or list-of-strings field they find rather than naming a domain field, which is
good enough to force the repair pipeline's re-ask path without `roc.harness.llm` knowing the
shape of `Diagnosis`/`RemediationPlan`/etc.
"""

import json
import re
from typing import Any

PROSE_PREFIX = "Sure! Here is the analysis: "
PROSE_SUFFIX = " Let me know if you need anything else."
HALLUCINATED_REF = "E99"
BAD_ENUM_VALUE = "FILE_LATE"


def _cut_after_n_top_level_commas(text: str, n: int) -> str:
    """The prefix of `text` through the end of its `n`-th top-level (depth==1) comma --
    `prose_wrapped_truncated`'s "cut right after the second field" (so required fields are
    always missing)."""
    depth = 0
    in_string = False
    escape = False
    commas_seen = 0
    for i, ch in enumerate(text):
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
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        elif ch == "," and depth == 1:
            commas_seen += 1
            if commas_seen == n:
                return text[: i + 1]
    return text


def _mutate_first(obj: dict[str, Any], predicate: Any, mutate: Any) -> bool:
    for key, value in obj.items():
        if predicate(value):
            obj[key] = mutate(value)
            return True
    return False


def corrupt_llm_content(content: str, variant: str) -> str:
    if variant == "prose_wrapped":
        return f"{PROSE_PREFIX}{content}{PROSE_SUFFIX}"
    if variant == "code_fenced":
        return f"```json\n{content}\n```"
    if variant == "trailing_comma":
        stripped = content.rstrip()
        if stripped.endswith("}"):
            return stripped[:-1] + ",}"
        return content
    if variant == "single_quotes":
        return content.replace('"', "'")
    if variant == "truncated":
        return content[: max(1, int(len(content) * 0.7))]
    if variant == "prose_wrapped_truncated":
        return f"{PROSE_PREFIX}{_cut_after_n_top_level_commas(content, 2)}"

    try:
        parsed = json.loads(content)
    except ValueError:
        return content[: max(1, int(len(content) * 0.7))]
    if not isinstance(parsed, dict):
        return content

    if variant == "missing_field":
        if parsed:
            del parsed[sorted(parsed)[0]]
        return json.dumps(parsed, sort_keys=True)
    if variant == "bad_enum":
        _mutate_first(
            parsed,
            lambda v: isinstance(v, str) and bool(re.fullmatch(r"[A-Z][A-Z_]*", v)),
            lambda _v: BAD_ENUM_VALUE,
        )
        return json.dumps(parsed, sort_keys=True)
    if variant == "hallucinated_ref":
        appended = _mutate_first(
            parsed,
            lambda v: isinstance(v, list) and len(v) > 0 and all(isinstance(x, str) for x in v),
            lambda v: [*v, HALLUCINATED_REF],
        )
        if not appended:
            parsed["_hallucinated_ref"] = HALLUCINATED_REF
        return json.dumps(parsed, sort_keys=True)
    return content
