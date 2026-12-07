"""The context builder (§9.9.3, P7.4).

Every prompt gets a token budget from `harness.yaml`'s `context.per_prompt_budget_tokens`.
`build()` fits the sections into it deterministically — trim each to its own ceiling, then
shrink and drop the least important ones until the whole thing fits — and returns a manifest
saying exactly what it did. The manifest is attached to the `llm.call` span and the job sheet,
so a surprising answer can always be traced back to what the model was actually shown.

Nothing here is heuristic about *importance*: priorities and ceilings are declared, the
must-keep sections are never dropped, and if the must-keep sections alone do not fit, that is
`ContextOverflow` rather than a silent truncation of something a prompt depends on.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from roc.harness.errors import ContextOverflow

TokenCounter = Callable[[str], int]


@dataclass(frozen=True)
class Section:
    """One labelled piece of a prompt's variable set.

    `trimmer` is how a section shrinks: digests re-render themselves by priority (dropping
    whole ERROR/WARN groups), everything else falls back to head-and-tail truncation.
    """

    name: str
    priority: int
    text: str
    min_tokens: int = 0
    max_tokens: int = 10_000
    must_keep: bool = False
    trimmer: Callable[[int], str] | None = None

    def shrink(self, budget: int, count_tokens: TokenCounter) -> str:
        if budget <= 0:
            return ""
        if count_tokens(self.text) <= budget:
            return self.text
        if self.trimmer is not None:
            return self.trimmer(budget)
        return head_and_tail(self.text, budget, count_tokens)


@dataclass(frozen=True)
class BuiltContext:
    texts: dict[str, str]
    manifest: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return int(self.manifest.get("total_tokens", 0))


def head_and_tail(text: str, max_tokens: int, count_tokens: TokenCounter) -> str:
    """Keep the beginning and the end, mark the gap (§9.9.3 step 1, non-digest sections).

    Both ends matter for the sections this applies to: a runbook's front matter is at the top
    and its verification steps at the bottom, and a feedback list's newest entry is last.
    """
    if max_tokens <= 0:
        return ""
    if count_tokens(text) <= max_tokens:
        return text
    marker = "\n… trimmed for space …\n"
    lines = text.splitlines()
    if len(lines) > 2:
        head, tail = 1, 1
        best = f"{lines[0]}{marker}{lines[-1]}"
        if count_tokens(best) > max_tokens:
            return _clip_chars(text, max_tokens, count_tokens)
        while head + tail < len(lines):
            grow_head = head <= tail
            candidate_head = head + (1 if grow_head else 0)
            candidate_tail = tail + (0 if grow_head else 1)
            candidate = (
                "\n".join(lines[:candidate_head]) + marker + "\n".join(lines[-candidate_tail:])
            )
            if count_tokens(candidate) > max_tokens:
                break
            head, tail, best = candidate_head, candidate_tail, candidate
        return best
    return _clip_chars(text, max_tokens, count_tokens)


def _clip_chars(text: str, max_tokens: int, count_tokens: TokenCounter) -> str:
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if count_tokens(text[:middle]) <= max_tokens:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def build(
    sections: Sequence[Section],
    budget_tokens: int,
    model: str,
    *,
    count_tokens: TokenCounter | None = None,
    prompt_id: str = "context",
) -> BuiltContext:
    """Fit `sections` into `budget_tokens` and report what it took (§9.9.3 steps 1-5).

    `model` only selects the tokeniser; pass `count_tokens` to override it (the gateway's
    `count_tokens` is the default, which is what keeps every `litellm` import inside the
    gateway modules per I1).
    """
    counter = count_tokens or _gateway_counter(model)

    # 1. every section down to its own ceiling
    texts: dict[str, str] = {}
    truncated: dict[str, bool] = {}
    for section in sections:
        text = section.shrink(section.max_tokens, counter)
        texts[section.name] = text
        truncated[section.name] = text != section.text

    dropped: list[str] = []
    order = sorted(sections, key=lambda s: (s.priority, s.name))  # least important first

    # 2. shrink, then drop, the lowest-priority non-must sections
    def total() -> int:
        return sum(counter(text) for text in texts.values())

    for section in order:
        if total() <= budget_tokens:
            break
        if section.must_keep:
            continue
        over = total() - budget_tokens
        current = counter(texts[section.name])
        floor = min(section.min_tokens, current)
        if current - floor >= over:
            texts[section.name] = section.shrink(current - over, counter)
            truncated[section.name] = True
            continue
        if floor > 0:
            texts[section.name] = section.shrink(floor, counter)
            truncated[section.name] = True
            if total() <= budget_tokens:
                break
        texts[section.name] = ""
        truncated[section.name] = True
        dropped.append(section.name)

    # 3. must-keep sections alone over budget -> ContextOverflow (never a silent truncation)
    if total() > budget_tokens:
        must = [s.name for s in sections if s.must_keep]
        raise ContextOverflow(prompt_id, total(), budget_tokens, must)

    per_section = {
        section.name: {
            "tokens": counter(texts[section.name]),
            "truncated": bool(truncated[section.name] and section.name not in dropped),
            "dropped": section.name in dropped,
        }
        for section in sections
    }
    manifest: dict[str, Any] = {
        "prompt_id": prompt_id,
        "model": model,
        "sections": per_section,
        "total_tokens": sum(entry["tokens"] for entry in per_section.values()),
        "budget_tokens": budget_tokens,
        "dropped": dropped,
    }
    kept = {name: text for name, text in texts.items() if text}
    return BuiltContext(texts=kept, manifest=manifest)


def _gateway_counter(model: str) -> TokenCounter:
    from roc.harness.llm import count_tokens as gateway_count_tokens

    def counter(text: str) -> int:
        return gateway_count_tokens(model, text)

    return counter
