"""Wilson interval and exact McNemar (§9.13.6), stdlib-only. Values hand-checked against the
formulas in implementation.md rather than any third-party stats library."""

import pytest

from roc.eval.stats import mcnemar_exact, mcnemar_exact_from_pairs, wilson_interval


def test_wilson_interval_of_zero_trials_is_degenerate() -> None:
    interval = wilson_interval(0, 0)
    assert (interval.point, interval.low, interval.high) == (0.0, 0.0, 0.0)


def test_wilson_interval_19_of_20() -> None:
    # Hand-computed from the §9.13.6 formula: p=0.95, z=1.96, n=20.
    interval = wilson_interval(19, 20)
    assert interval.point == pytest.approx(0.95, abs=1e-9)
    assert interval.low == pytest.approx(0.7639, abs=1e-3)
    assert interval.high == pytest.approx(0.9911, abs=1e-3)


def test_wilson_interval_1_of_1_matches_the_textbook_value() -> None:
    interval = wilson_interval(1, 1)
    assert interval.point == 1.0
    assert interval.low == pytest.approx(0.2065, abs=1e-3)
    assert interval.high == 1.0  # clipped


def test_wilson_interval_clips_to_0_and_1() -> None:
    zero = wilson_interval(0, 20)
    assert zero.low == 0.0
    one = wilson_interval(20, 20)
    assert one.high == 1.0


def test_wilson_interval_narrows_with_more_data_at_the_same_proportion() -> None:
    small = wilson_interval(9, 10)
    large = wilson_interval(900, 1000)
    assert (large.high - large.low) < (small.high - small.low)


def test_mcnemar_exact_no_discordant_pairs_is_1() -> None:
    assert mcnemar_exact(0, 0) == 1.0


def test_mcnemar_exact_one_discordant_pair_is_1() -> None:
    # n=1, k=0: tail = C(1,0)*0.5^1 = 0.5; p = min(1, 2*0.5) = 1.0.
    assert mcnemar_exact(1, 0) == 1.0
    assert mcnemar_exact(0, 1) == 1.0


def test_mcnemar_exact_five_vs_zero() -> None:
    # n=5, k=0: tail = C(5,0)*0.5^5 = 1/32; p = 2/32 = 0.0625.
    assert mcnemar_exact(5, 0) == pytest.approx(0.0625, abs=1e-9)


def test_mcnemar_exact_is_symmetric_in_b_and_c() -> None:
    assert mcnemar_exact(7, 2) == mcnemar_exact(2, 7)


def test_mcnemar_exact_smaller_for_larger_discordance_imbalance() -> None:
    assert mcnemar_exact(10, 0) < mcnemar_exact(6, 4)


def test_mcnemar_exact_from_pairs_matches_manual_counts() -> None:
    on = [True, True, False, True, False]
    off = [False, True, False, False, False]
    # b (on-only) = indices 0, 3 -> 2; c (off-only) = none -> 0.
    assert mcnemar_exact_from_pairs(on, off) == mcnemar_exact(2, 0)


def test_mcnemar_exact_from_pairs_rejects_mismatched_lengths() -> None:
    with pytest.raises(ValueError, match="same length"):
        mcnemar_exact_from_pairs([True], [True, False])
