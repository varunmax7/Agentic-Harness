"""Log determinism and signal presence (§P2.3)."""

from datetime import datetime

from roc.mockenv.clock import IST
from roc.mockenv.logs import LogSignal, generate_log_lines


def test_same_inputs_produce_identical_lines() -> None:
    start = datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST)
    signals = [LogSignal(pos=0.5, level="ERROR", logger="x.y", msg="boom")]
    a = generate_log_lines(
        job_id="j",
        run_id="j-r0",
        seed=42,
        start=start,
        noise_lines=300,
        signals=signals,
        red_herrings=[],
    )
    b = generate_log_lines(
        job_id="j",
        run_id="j-r0",
        seed=42,
        start=start,
        noise_lines=300,
        signals=signals,
        red_herrings=[],
    )
    assert a == b


def test_different_run_id_changes_noise_but_keeps_signal() -> None:
    start = datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST)
    signals = [LogSignal(pos=0.5, level="ERROR", logger="x.y", msg="boom")]
    a = generate_log_lines(
        job_id="j",
        run_id="j-r0",
        seed=42,
        start=start,
        noise_lines=300,
        signals=signals,
        red_herrings=[],
    )
    b = generate_log_lines(
        job_id="j",
        run_id="j-r1",
        seed=42,
        start=start,
        noise_lines=300,
        signals=signals,
        red_herrings=[],
    )
    assert a != b
    assert any(line.msg == "boom" for line in a)
    assert any(line.msg == "boom" for line in b)


def test_signal_lands_near_its_requested_position() -> None:
    start = datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST)
    signals = [LogSignal(pos=0.9, level="ERROR", logger="x.y", msg="late-signal")]
    lines = generate_log_lines(
        job_id="j",
        run_id="j-r0",
        seed=1,
        start=start,
        noise_lines=399,
        signals=signals,
        red_herrings=[],
    )
    total = len(lines)
    assert total == 400
    hit = next(line for line in lines if line.msg == "late-signal")
    assert abs(hit.seq / (total - 1) - 0.9) < 0.01


def test_line_count_in_expected_range() -> None:
    start = datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST)
    signals = [LogSignal(pos=0.6, level="ERROR", logger="x.y", msg="err")]
    lines = generate_log_lines(
        job_id="j",
        run_id="j-r0",
        seed=1,
        start=start,
        noise_lines=380,
        signals=signals,
        red_herrings=[],
    )
    assert 300 <= len(lines) <= 500
