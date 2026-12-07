"""The context builder (§9.9.3, P7.4): fitting sections into a token budget."""

from hypothesis import given, settings
from hypothesis import strategies as st

from roc.harness.context.builder import Section, build, head_and_tail
from roc.harness.errors import ContextOverflow


def words(n: int, word: str = "lorem ") -> str:
    return (word * n).strip()


# --------------------------------------------------------------------------- head_and_tail


def test_head_and_tail_keeps_text_under_budget_unchanged():
    text = "short text"
    assert head_and_tail(text, 100, len) == text


def test_head_and_tail_keeps_the_beginning_and_the_end():
    text = "\n".join(f"line {i}" for i in range(50))
    trimmed = head_and_tail(text, 60, len)
    assert trimmed.splitlines()[0] == "line 0"
    assert trimmed.splitlines()[-1] == "line 49"
    assert "trimmed for space" in trimmed
    assert len(trimmed) <= 60


def test_head_and_tail_never_exceeds_the_budget():
    text = "\n".join(f"a longer line number {i} with some words in it" for i in range(30))
    for budget in (5, 20, 60, 200, 1000):
        assert len(head_and_tail(text, budget, len)) <= max(budget, 1) or budget <= 0


# --------------------------------------------------------------------------------- build


def test_every_section_fits_when_the_budget_is_generous():
    sections = [
        Section("instructions", 100, "a" * 50, must_keep=True),
        Section("alert", 90, "b" * 50, must_keep=True),
        Section("evidence_digest", 60, "c" * 50),
    ]
    built = build(sections, 1000, "gpt-4o-mini", count_tokens=len)
    assert built.texts["instructions"] == "a" * 50
    assert built.texts["alert"] == "b" * 50
    assert built.texts["evidence_digest"] == "c" * 50
    assert built.manifest["dropped"] == []
    assert built.total_tokens == 150


def test_the_lowest_priority_non_must_section_is_dropped_first():
    sections = [
        Section("instructions", 100, words(20), must_keep=True),
        Section("job_sheet", 10, words(20), max_tokens=200),
        Section("memory_hints", 5, words(20), max_tokens=200),
    ]
    built = build(sections, len(words(20)) + 1, "gpt-4o-mini", count_tokens=len)
    assert "memory_hints" in built.manifest["dropped"]
    assert built.manifest["sections"]["instructions"]["dropped"] is False


def test_must_keep_sections_are_never_dropped():
    sections = [
        Section("instructions", 100, words(30), must_keep=True),
        Section("alert", 90, words(30), must_keep=True),
    ]
    budget = len(words(30)) * 2  # exactly enough for both must-keep sections
    built = build(sections, budget, "gpt-4o-mini", count_tokens=len)
    assert built.manifest["dropped"] == []
    assert built.texts["instructions"] and built.texts["alert"]


def test_must_keep_overflow_raises_context_overflow_not_a_silent_truncation():
    sections = [
        Section("instructions", 100, words(100), must_keep=True),
        Section("alert", 90, words(100), must_keep=True),
    ]
    try:
        build(sections, 10, "gpt-4o-mini", count_tokens=len, prompt_id="diagnose")
        raised = False
    except ContextOverflow as exc:
        raised = True
        assert exc.prompt_id == "diagnose"
        assert set(exc.sections) == {"instructions", "alert"}
    assert raised


def test_manifest_token_sum_equals_the_total():
    sections = [
        Section("instructions", 100, words(10), must_keep=True),
        Section("evidence_digest", 60, words(40), max_tokens=30),
        Section("job_sheet", 10, words(5)),
    ]
    budget = len(words(10)) + 15  # fits instructions must-keep plus a little more
    built = build(sections, budget, "gpt-4o-mini", count_tokens=len)
    per_section_sum = sum(e["tokens"] for e in built.manifest["sections"].values())
    assert per_section_sum == built.manifest["total_tokens"]


def test_a_section_over_its_own_max_tokens_is_trimmed_before_budget_allocation():
    section = Section("evidence_digest", 60, words(500), max_tokens=20)
    built = build(
        [Section("instructions", 100, "x", must_keep=True), section],
        1000,
        "x",
        count_tokens=len,
    )
    assert len(built.texts["evidence_digest"]) <= 20
    assert built.manifest["sections"]["evidence_digest"]["truncated"] is True


def test_a_custom_trimmer_is_used_instead_of_head_and_tail():
    calls = []

    def trimmer(budget: int) -> str:
        calls.append(budget)
        return "TRIMMED"

    section = Section("evidence_digest", 60, words(100), max_tokens=1000, trimmer=trimmer)
    built = build([Section("instructions", 100, "x", must_keep=True), section], len("x") + 5, "m")
    assert built.texts.get("evidence_digest", "") in ("", "TRIMMED")
    if built.texts.get("evidence_digest"):
        assert calls


# ----------------------------------------------------------------------- property tests


@given(
    st.lists(
        st.tuples(
            st.text(alphabet="abcdefghij", min_size=1, max_size=12).map(lambda s: f"sec_{s}"),
            st.integers(min_value=1, max_value=100),
            st.text(min_size=0, max_size=200),
            st.booleans(),
        ),
        min_size=1,
        max_size=8,
        unique_by=lambda t: t[0],
    ),
    st.integers(min_value=50, max_value=2000),
)
@settings(max_examples=200)
def test_budget_is_never_exceeded_unless_must_keep_sections_alone_overflow(entries, budget):
    sections = [
        Section(name, priority, text, max_tokens=max(len(text), 1), must_keep=must_keep)
        for name, priority, text, must_keep in entries
    ]
    must_keep_tokens = sum(len(s.text) for s in sections if s.must_keep)
    try:
        built = build(sections, budget, "gpt-4o-mini", count_tokens=len)
    except ContextOverflow:
        assert must_keep_tokens > budget
        return
    assert built.total_tokens <= budget


@given(
    st.lists(
        st.tuples(
            st.text(alphabet="abcdefghij", min_size=1, max_size=12).map(lambda s: f"sec_{s}"),
            st.integers(min_value=1, max_value=100),
            st.text(min_size=1, max_size=200),
        ),
        min_size=1,
        max_size=8,
        unique_by=lambda t: t[0],
    ),
)
@settings(max_examples=100)
def test_must_keep_sections_are_never_in_the_dropped_list(entries):
    sections = [
        Section(name, priority, text, max_tokens=len(text) + 10, must_keep=True)
        for name, priority, text in entries
    ]
    total = sum(len(s.text) for s in sections)
    # exactly enough budget: nothing should be dropped
    built = build(sections, total, "gpt-4o-mini", count_tokens=len)
    assert built.manifest["dropped"] == []


@given(
    st.lists(
        st.tuples(
            st.text(alphabet="abcdefghij", min_size=1, max_size=12).map(lambda s: f"sec_{s}"),
            st.integers(min_value=1, max_value=100),
            st.text(min_size=0, max_size=200),
        ),
        min_size=1,
        max_size=8,
        unique_by=lambda t: t[0],
    ),
    st.integers(min_value=50, max_value=2000),
)
@settings(max_examples=200)
def test_manifest_token_sum_always_equals_total(entries, budget):
    sections = [
        Section(name, priority, text, max_tokens=max(len(text), 1))
        for name, priority, text in entries
    ]
    try:
        built = build(sections, budget, "gpt-4o-mini", count_tokens=len)
    except ContextOverflow:
        return
    per_section_sum = sum(e["tokens"] for e in built.manifest["sections"].values())
    assert per_section_sum == built.manifest["total_tokens"]
