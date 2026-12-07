"""Statistics for the evaluation report (§9.13.6). Stdlib only — no numpy/scipy dependency."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from math import comb

Z_95 = 1.96


@dataclass(frozen=True)
class WilsonInterval:
    point: float
    low: float
    high: float


def wilson_interval(successes: int, n: int, z: float = Z_95) -> WilsonInterval:
    """Wilson score 95% interval for a binomial proportion. `n=0` is a degenerate 0/0/0."""
    if n == 0:
        return WilsonInterval(point=0.0, low=0.0, high=0.0)
    p = successes / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))) / denom
    return WilsonInterval(point=p, low=max(0.0, centre - half), high=min(1.0, centre + half))


def mcnemar_exact(b: int, c: int) -> float:
    """Exact two-sided McNemar test on the two discordant-pair counts: `b` resolved only with
    healing on, `c` resolved only with healing off (§9.13.6)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(comb(n, i) for i in range(k + 1)) * 0.5**n
    return min(1.0, 2 * tail)


def mcnemar_exact_from_pairs(on_resolved: Sequence[bool], off_resolved: Sequence[bool]) -> float:
    """`mcnemar_exact` from two same-length, paired (same scenario/seed) outcome sequences."""
    if len(on_resolved) != len(off_resolved):
        raise ValueError("paired sequences must be the same length")
    b = sum(1 for on, off in zip(on_resolved, off_resolved, strict=True) if on and not off)
    c = sum(1 for on, off in zip(on_resolved, off_resolved, strict=True) if off and not on)
    return mcnemar_exact(b, c)
