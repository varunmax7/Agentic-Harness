"""Per-prompt section assembly (§9.9.3's default section table, P7.4).

`builder.build()` is the general mechanism — priorities, ceilings and a manifest. This module
is the *policy*: which sections a prompt gets, how important each one is, and how much of the
prompt's budget it may take. Keeping the two apart means the fitting algorithm can be property
-tested on synthetic sections while the real section table stays declarative and reviewable.

`instructions` is the prompt file itself (system block, injected schema, user skeleton). It is
counted but never emitted as a variable: it is the one section whose size the agent cannot
change at run time, so leaving it out of the accounting would mean every budget here was a
budget for the wrong thing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from roc.harness.context.builder import BuiltContext, Section, TokenCounter, build
from roc.harness.errors import ContextOverflow
from roc.harness.prompts import DEFAULT_PROMPTS_DIR, load_prompt_file, output_schema_json

INSTRUCTIONS = "instructions"
DEFAULT_BUDGET_TOKENS = 6_000
PLACEHOLDERS = frozenset({"", "(none)", "(no evidence collected)", "(no prior node activity)"})


@dataclass(frozen=True)
class SectionSpec:
    priority: int
    max_tokens: int = 10_000
    min_tokens: int = 0
    must_keep: bool = False
    must_keep_when_present: bool = False


# High priority → low, matching §9.9.3's default section list. `candidate_runbooks` is the
# `plan` prompt's name for that table's `runbooks` row; `facts` is the `report` prompt's
# harness-built block, which is must-keep for the same reason `alert` is — the report's facts
# may not come from the model, so they may not be dropped either.
SECTION_SPECS: dict[str, SectionSpec] = {
    INSTRUCTIONS: SectionSpec(priority=100, must_keep=True),
    "taxonomy": SectionSpec(priority=95, must_keep=True),
    "alert": SectionSpec(priority=90, must_keep=True),
    "facts": SectionSpec(priority=88, max_tokens=4_000, min_tokens=1_000, must_keep=True),
    "diagnosis": SectionSpec(priority=85, must_keep=True),
    "read_tool_catalog": SectionSpec(priority=80, must_keep=True),
    "candidate_runbooks": SectionSpec(
        priority=70, max_tokens=2_000, min_tokens=600, must_keep=True
    ),
    "evidence_digest": SectionSpec(priority=60, max_tokens=2_500, min_tokens=400),
    "feedback": SectionSpec(priority=50, must_keep_when_present=True),
    "memory_hints": SectionSpec(priority=40, max_tokens=600, min_tokens=80),
    "job_sheet": SectionSpec(priority=30, max_tokens=400, min_tokens=60),
}

FALLBACK_SPEC = SectionSpec(priority=10, max_tokens=1_000)


def instructions_text(
    prompt_id: str, version: str, *, prompts_dir: Path = DEFAULT_PROMPTS_DIR
) -> str:
    """The fixed cost of a prompt: its system block, its injected schema and its user skeleton.

    Read straight from the prompt file rather than from a rendered prompt, because the context
    has to be sized *before* anything is rendered — the variables are what this is sizing.
    """
    pf = load_prompt_file(prompt_id, version, prompts_dir=prompts_dir)
    return "\n".join([pf.system, output_schema_json(pf.output_schema), pf.user])


@dataclass
class ContextBuilder:
    """The `deps.context` service: one token budget per prompt, one manifest per build."""

    budgets: Mapping[str, int]
    model: str = "gpt-4o-mini"
    prompts_dir: Path = DEFAULT_PROMPTS_DIR
    count_tokens: TokenCounter | None = None

    def budget_for(self, prompt_id: str) -> int:
        return int(self.budgets.get(prompt_id, DEFAULT_BUDGET_TOKENS))

    def sections_for(
        self, prompt_id: str, version: str, parts: Mapping[str, str | Section]
    ) -> list[Section]:
        sections: list[Section] = [
            self._section(
                INSTRUCTIONS, instructions_text(prompt_id, version, prompts_dir=self.prompts_dir)
            )
        ]
        for name, part in parts.items():
            sections.append(part if isinstance(part, Section) else self._section(name, part))
        return sections

    def _section(self, name: str, text: str) -> Section:
        spec = SECTION_SPECS.get(name, FALLBACK_SPEC)
        must_keep = spec.must_keep or (
            spec.must_keep_when_present and text.strip() not in PLACEHOLDERS
        )
        return Section(
            name=name,
            priority=spec.priority,
            text=text,
            min_tokens=spec.min_tokens,
            max_tokens=spec.max_tokens,
            must_keep=must_keep,
        )

    def build(
        self, prompt_id: str, version: str, parts: Mapping[str, str | Section]
    ) -> BuiltContext:
        """Fit this prompt's sections into its budget and return the texts plus the manifest."""
        return build(
            self.sections_for(prompt_id, version, parts),
            self.budget_for(prompt_id),
            self.model,
            count_tokens=self.count_tokens,
            prompt_id=prompt_id,
        )

    def variables(
        self,
        prompt_id: str,
        version: str,
        parts: Mapping[str, str | Section],
        *,
        raw: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """`(variables, manifest)` — what a node hands to `LLMGateway.structured()`.

        Every part gets a value even when the builder dropped it: a prompt declares its inputs
        and `render_prompt` rejects a missing one (`StrictUndefined`), so a dropped section
        becomes an explicit "omitted" marker rather than a blank the model cannot interpret.

        `raw` is for the sections a prompt renders with `| tojson` (`alert`, `diagnosis`,
        `facts`): `parts` carries their JSON text so they are *counted*, and `raw` carries the
        object itself so the template still receives a mapping instead of a quoted string.
        Every one of them is must-keep, so the text the builder returns is the text that went
        in; if that ever stops being true, the mismatch is raised rather than shipped.
        """
        built = self.build(prompt_id, version, parts)
        variables: dict[str, Any] = {}
        for name in parts:
            if raw is not None and name in raw:
                entry = built.manifest["sections"][name]
                if entry["truncated"] or entry["dropped"]:
                    raise ContextOverflow(
                        prompt_id,
                        built.manifest["total_tokens"],
                        built.manifest["budget_tokens"],
                        [name],
                    )
                variables[name] = raw[name]
                continue
            text = built.texts.get(name, "")
            variables[name] = text if text else "(omitted: context budget)"
        return variables, built.manifest


def digest_section(name: str, digest: Any, count_tokens: TokenCounter | None = None) -> Section:
    """Wrap a `LogDigest`/`EvidenceDigest` so the builder shrinks it by *its* priority rules."""
    spec = SECTION_SPECS.get(name, FALLBACK_SPEC)
    counter: TokenCounter = count_tokens or len
    return Section(
        name=name,
        priority=spec.priority,
        text=digest.render(),
        min_tokens=spec.min_tokens,
        max_tokens=spec.max_tokens,
        must_keep=spec.must_keep,
        trimmer=lambda budget: digest.render(max_tokens=budget, count_tokens=counter),
    )
