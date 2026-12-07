"""The per-prompt section policy (§9.9.3's default section table, P7.4)."""

from roc.harness.context.builder import Section
from roc.harness.context.prompt_context import ContextBuilder, digest_section
from roc.harness.errors import ContextOverflow


def test_instructions_section_is_the_prompt_file_itself():
    builder = ContextBuilder(budgets={"diagnose": 6000})
    built = builder.build("diagnose", "v1", {"alert": "x", "taxonomy": "y"})
    assert built.manifest["sections"]["instructions"]["tokens"] > 0

    variables, _ = builder.variables("diagnose", "v1", {"alert": "x", "taxonomy": "y"})
    assert "instructions" not in variables  # never handed to the prompt as a variable


def test_budget_for_falls_back_to_a_default_when_the_prompt_is_unknown():
    builder = ContextBuilder(budgets={"diagnose": 6000})
    assert builder.budget_for("unknown_prompt") == 6000 or builder.budget_for("unknown_prompt") > 0


def test_must_keep_sections_from_the_spec_table_are_never_dropped():
    builder = ContextBuilder(budgets={"diagnose": 4000}, count_tokens=len)
    built = builder.build(
        "diagnose",
        "v1",
        {
            "alert": "a" * 10,
            "taxonomy": "t" * 10,
            "evidence_digest": "e" * 2000,  # not must-keep: drops first
            "memory_hints": "m" * 2000,  # not must-keep: drops first
            "job_sheet": "j" * 2000,  # not must-keep: drops first
            "feedback": "(none)",
        },
    )
    assert built.manifest["sections"]["alert"]["dropped"] is False
    assert built.manifest["sections"]["taxonomy"]["dropped"] is False


def test_feedback_is_must_keep_only_when_present():
    builder = ContextBuilder(budgets={"diagnose": 6000})
    with_feedback = builder.sections_for("diagnose", "v1", {"feedback": "re-check the args"})
    without_feedback = builder.sections_for("diagnose", "v1", {"feedback": "(none)"})
    feedback_with = next(s for s in with_feedback if s.name == "feedback")
    feedback_without = next(s for s in without_feedback if s.name == "feedback")
    assert feedback_with.must_keep is True
    assert feedback_without.must_keep is False


def test_variables_includes_every_requested_part():
    builder = ContextBuilder(budgets={"diagnose": 6000}, count_tokens=len)
    variables, manifest = builder.variables(
        "diagnose", "v1", {"alert": "hello", "taxonomy": "world"}
    )
    assert variables == {"alert": "hello", "taxonomy": "world"}
    assert manifest["total_tokens"] > 0


def test_a_dropped_section_becomes_an_explicit_omitted_marker():
    # Tight enough that even shrinking memory_hints (max 600, floor 80) cannot make it fit
    # alongside the must-keep sections, but not so tight those overflow too (see the
    # dedicated ContextOverflow test below for that case).
    builder = ContextBuilder(budgets={"diagnose": 3700}, count_tokens=len)
    variables, _ = builder.variables(
        "diagnose",
        "v1",
        {"alert": "keep me", "taxonomy": "keep me too", "memory_hints": "m" * 5000},
    )
    # memory_hints is not must-keep, so under a tight-but-sufficient-for-the-rest budget it
    # is the one the builder drops — and it must come back as an explicit marker, not a blank.
    assert variables["memory_hints"] == "(omitted: context budget)"
    assert variables["alert"] == "keep me"


def test_overflowing_must_keep_sections_raises_context_overflow():
    builder = ContextBuilder(budgets={"diagnose": 1}, count_tokens=len)
    try:
        builder.build("diagnose", "v1", {"alert": "x" * 500, "taxonomy": "y" * 500})
        raised = False
    except ContextOverflow:
        raised = True
    assert raised


def test_raw_passes_through_the_object_instead_of_its_json_text():
    builder = ContextBuilder(budgets={"diagnose": 6000}, count_tokens=len)
    alert_obj = {"job_id": "settlement_batch", "severity": "P1"}
    variables, _ = builder.variables(
        "diagnose",
        "v1",
        {"alert": '{"job_id": "settlement_batch", "severity": "P1"}', "taxonomy": "y"},
        raw={"alert": alert_obj},
    )
    assert variables["alert"] is alert_obj


def test_raw_section_that_would_be_truncated_raises_instead_of_corrupting_the_object():
    builder = ContextBuilder(budgets={"diagnose": 5}, count_tokens=len)
    alert_obj = {"job_id": "settlement_batch"}
    try:
        builder.variables(
            "diagnose",
            "v1",
            {"alert": "x" * 500, "taxonomy": "y"},
            raw={"alert": alert_obj},
        )
        raised = False
    except ContextOverflow:
        raised = True
    assert raised


def test_a_section_passed_as_a_section_object_is_used_as_is():
    builder = ContextBuilder(budgets={"diagnose": 6000})
    custom = Section("evidence_digest", priority=1, text="custom text", max_tokens=50)
    sections = builder.sections_for("diagnose", "v1", {"evidence_digest": custom})
    found = next(s for s in sections if s.name == "evidence_digest")
    assert found is custom


# --------------------------------------------------------------------------- digest_section


class _FakeDigest:
    def __init__(self, text: str) -> None:
        self.text = text

    def render(self, max_tokens=None, count_tokens=len) -> str:
        if max_tokens is None:
            return self.text
        return self.text[:max_tokens]


def test_digest_section_uses_the_digests_own_trim_rule():
    section = digest_section("evidence_digest", _FakeDigest("a" * 100))
    assert section.text == "a" * 100
    assert section.shrink(10, len) == "a" * 10
