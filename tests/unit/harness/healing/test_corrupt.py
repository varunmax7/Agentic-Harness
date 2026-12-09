import json

import pytest

from roc.harness.healing.corrupt import corrupt_llm_content
from roc.harness.healing.repair import deterministic_fix

GOOD = json.dumps(
    {
        "root_cause": "DISK_FULL",
        "summary": "disk full",
        "evidence_refs": ["E1", "E2"],
        "affected": {"job_id": "x"},
        "confidence": 0.8,
        "alternatives": [],
    },
    sort_keys=True,
)


@pytest.mark.parametrize(
    "variant", ["prose_wrapped", "code_fenced", "trailing_comma", "single_quotes"]
)
def test_deterministically_fixable_variants_round_trip(variant: str) -> None:
    corrupted = corrupt_llm_content(GOOD, variant)
    assert corrupted != GOOD
    fixed = deterministic_fix(corrupted)
    assert fixed == json.loads(GOOD)


def test_truncated_is_not_valid_json() -> None:
    corrupted = corrupt_llm_content(GOOD, "truncated")
    with pytest.raises(json.JSONDecodeError):
        json.loads(corrupted)


def test_prose_wrapped_truncated_drops_required_fields() -> None:
    corrupted = corrupt_llm_content(GOOD, "prose_wrapped_truncated")
    fixed = deterministic_fix(corrupted)
    # Either unrecoverable, or recovered into an object missing most of the schema.
    assert fixed is None or len(fixed) <= 2


def test_missing_field_drops_exactly_one_top_level_key() -> None:
    corrupted = corrupt_llm_content(GOOD, "missing_field")
    parsed = json.loads(corrupted)
    original = json.loads(GOOD)
    assert len(parsed) == len(original) - 1


def test_bad_enum_mutates_an_enum_looking_value() -> None:
    corrupted = corrupt_llm_content(GOOD, "bad_enum")
    parsed = json.loads(corrupted)
    assert parsed["root_cause"] == "FILE_LATE"


def test_hallucinated_ref_appends_a_fabricated_id() -> None:
    corrupted = corrupt_llm_content(GOOD, "hallucinated_ref")
    parsed = json.loads(corrupted)
    assert "E99" in parsed["evidence_refs"]
