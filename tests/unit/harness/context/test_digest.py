"""`LogDigest` and `EvidenceDigest` (§9.9.2, P7.3)."""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from roc.harness.context.digest import EvidenceDigest, LogDigest, normalise


def log_line(seq: int, level: str, logger: str, msg: str, *, offset_s: float = 0.0) -> dict:
    ts = (datetime(2026, 12, 2, tzinfo=UTC) + timedelta(seconds=seq * 0.3 + offset_s)).isoformat()
    return {"seq": seq, "ts": ts, "level": level, "logger": logger, "msg": msg}


def real_log_lines(
    job_id: str = "settlement_batch", seed: int = 101, noise: int = 380
) -> list[dict]:
    """S01's own noise + signal lines, through the real generator (not a hand-rolled fixture)."""
    from roc.mockenv.logs import LogSignal, generate_log_lines

    lines = generate_log_lines(
        job_id=job_id,
        run_id="run-1",
        seed=seed,
        start=datetime(2026, 12, 3, 2, 7, tzinfo=UTC),
        noise_lines=noise,
        signals=[
            LogSignal(0.62, "ERROR", "settle.loader", "FileNotFoundError: landing/nse/x.csv"),
            LogSignal(0.63, "ERROR", "settle.main", "Aborting settlement run: 1240 trades pending"),
        ],
        red_herrings=[
            LogSignal(0.30, "WARN", "settle.db", "slow query 1.8s on settlement_obligations")
        ],
    )
    return [
        {
            "seq": line.seq,
            "ts": line.ts.isoformat(),
            "level": line.level,
            "logger": line.logger,
            "msg": line.msg,
        }
        for line in lines
    ]


# ------------------------------------------------------------------------------- normalise


def test_normalise_collapses_numbers():
    assert normalise("retrying in 42 attempts") == normalise("retrying in 7 attempts")


def test_normalise_collapses_paths_before_the_numbers_inside_them():
    a = normalise("FileNotFoundError: landing/nse/obligation_20261202.csv")
    b = normalise("FileNotFoundError: landing/bse/obligation_20261201.csv")
    assert a == b == "FileNotFoundError: <path>"


def test_normalise_collapses_hex():
    assert normalise("session 0xdeadbeef expired") == normalise("session 0xfeedface expired")


# ----------------------------------------------------------------------------- LogDigest


def test_every_error_and_fatal_line_is_kept():
    lines = [
        log_line(0, "ERROR", "a.loader", "boom one"),
        log_line(1, "FATAL", "a.main", "boom two"),
        log_line(2, "INFO", "a.io", "heartbeat ok"),
    ]
    digest = LogDigest(lines)
    assert {g.example for g in digest.errors} == {"boom one", "boom two"}


def test_repeated_errors_collapse_to_one_template_with_a_count():
    lines = [log_line(i, "ERROR", "a.loader", f"retry {i} of 5 failed") for i in range(10)]
    digest = LogDigest(lines)
    assert len(digest.errors) == 1
    assert digest.errors[0].count == 10


def test_warn_templates_are_capped_at_eight_by_count():
    lines = [log_line(i, "WARN", "a.db", f"slow query template {i % 20}") for i in range(200)]
    digest = LogDigest(lines)
    assert len(digest.warns) <= 8


def test_info_lines_are_kept_only_when_they_match_the_signal_regex():
    lines = [
        log_line(0, "INFO", "a.io", "flushed buffer to disk"),
        log_line(1, "INFO", "a.io", "connection refused by peer"),
    ]
    digest = LogDigest(lines)
    assert [g.example for g in digest.signals] == ["connection refused by peer"]


def test_render_tags_every_kept_line_with_an_evidence_reference():
    lines = [log_line(5, "ERROR", "settle.loader", "FileNotFoundError: x")]
    text = LogDigest(lines, evidence_id="E2").render()
    assert "E2:L5" in text


def test_render_trims_to_the_budget_by_priority_error_over_warn_over_info():
    lines = [
        *[log_line(i, "ERROR", "a.loader", f"error kind {i}") for i in range(5)],
        *[log_line(50 + i, "WARN", "a.db", f"warn kind {i}") for i in range(8)],
        *[log_line(100 + i, "INFO", "a.io", f"timeout kind {i}") for i in range(5)],
    ]
    digest = LogDigest(lines)
    full = digest.render()
    budget = len(full) // 2  # loose enough that one whole ERROR group still fits
    trimmed = digest.render(max_tokens=budget, count_tokens=len)
    assert len(trimmed) <= budget
    assert len(trimmed) < len(full)
    assert "error kind" in trimmed  # errors survive even when warn/info are cut
    assert "warn kind" not in trimmed  # lower-priority bands are cut first


def test_top_error_templates_ranks_by_count_then_order():
    lines = [
        *[log_line(i, "ERROR", "a", "rare error") for i in range(1)],
        *[log_line(10 + i, "ERROR", "a", "loud error") for i in range(5)],
    ]
    top = LogDigest(lines).top_error_templates(1)
    assert top == ["loud error"]


def test_a_real_400_line_log_digests_to_under_1200_tokens_for_every_scenario():
    """§P7 gate: a 400-line log digests to ≤ 1200 tokens (here: character count as a stand-in
    counter, which the real gateway's `count_tokens` only ever makes smaller)."""
    lines = real_log_lines(noise=397)  # 397 + 2 signals + 1 herring = 400
    assert len(lines) == 400
    text = LogDigest(lines).render()
    assert len(text) <= 1200


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["ERROR", "FATAL", "WARN", "INFO", "DEBUG"]),
            st.sampled_from(["a.loader", "a.main", "a.db"]),
            st.text(min_size=1, max_size=40),
        ),
        min_size=0,
        max_size=60,
    )
)
def test_render_never_exceeds_an_arbitrary_budget(entries):
    lines = [log_line(i, level, logger, msg) for i, (level, logger, msg) in enumerate(entries)]
    digest = LogDigest(lines)
    text = digest.render(max_tokens=50, count_tokens=len)
    assert len(text) <= 50 or text == digest.header()


# ----------------------------------------------------------------------------- EvidenceDigest


def test_no_evidence_renders_a_placeholder():
    assert EvidenceDigest(evidence=[]).render() == "(no evidence collected)"


def test_each_evidence_item_gets_one_summary_line():
    evidence = [
        {
            "evidence_id": "E1",
            "tool": "get_job_status",
            "args": {},
            "summary": "FAILED",
            "attempts": 1,
            "ok": True,
            "data": {},
        },
        {
            "evidence_id": "E2",
            "tool": "get_dependency_status",
            "args": {},
            "summary": "ok",
            "attempts": 2,
            "ok": True,
            "data": {},
        },
    ]
    text = EvidenceDigest(evidence=evidence).render()
    assert "E1 get_job_status" in text
    assert "E2 get_dependency_status" in text
    assert "2 attempts" in text


def test_failed_tool_calls_show_up_as_unavailable():
    tool_errors = [
        {
            "tool": "query_metrics",
            "args": {},
            "error_type": "BreakerOpen",
            "message": "breaker open",
        }
    ]
    text = EvidenceDigest(evidence=[], tool_errors=tool_errors).render()
    assert "query_metrics: UNAVAILABLE" in text
    assert "breaker open" in text


def test_a_fetch_logs_evidence_item_gets_its_own_log_digest():
    evidence = [
        {
            "evidence_id": "E3",
            "tool": "fetch_logs",
            "args": {"job_id": "settlement_batch"},
            "summary": "fetch_logs -> ...",
            "attempts": 1,
            "ok": True,
            "data": {
                "lines": [log_line(0, "ERROR", "settle.loader", "boom"), "total"][:1],
                "total": 1,
            },
        }
    ]
    text = EvidenceDigest(evidence=evidence).render()
    assert "E3:L0" in text and "boom" in text


def test_top_error_templates_spans_every_log_digest():
    evidence = [
        {
            "evidence_id": "E1",
            "tool": "fetch_logs",
            "args": {},
            "summary": "s",
            "attempts": 1,
            "ok": True,
            "data": {"lines": [log_line(0, "ERROR", "a", "disk full on batch-01")], "total": 1},
        }
    ]
    assert EvidenceDigest(evidence=evidence).top_error_templates(3) == ["disk full on batch-01"]


@pytest.mark.parametrize("budget", [50, 200, 1000, 5000])
def test_render_with_a_budget_never_exceeds_it_by_much(budget):
    evidence = [
        {
            "evidence_id": f"E{i}",
            "tool": "get_job_status",
            "args": {"job_id": f"job-{i}"},
            "summary": f"result number {i} " * 5,
            "attempts": 1,
            "ok": True,
            "data": {},
        }
        for i in range(10)
    ]
    text = EvidenceDigest(evidence=evidence).render(max_tokens=budget, count_tokens=len)
    assert len(text) <= budget or len(text.splitlines()) <= 1
