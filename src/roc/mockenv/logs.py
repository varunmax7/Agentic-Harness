"""Deterministic log-line generation (§P2.3).

Output depends only on ``(seed, job_id, run_id)`` plus the caller-supplied signals, never on
wall time or process-level hash randomization — two calls with the same inputs produce
byte-identical lines, which is what makes fault/log determinism testable.
"""

import hashlib
import random
from dataclasses import dataclass
from datetime import datetime, timedelta

NOISE_TEMPLATES: list[tuple[str, str, str]] = [
    ("INFO", "{job}.heartbeat", "heartbeat ok, uptime={a}s"),
    ("INFO", "{job}.progress", "batch progress {a}% ({b} rows processed)"),
    ("INFO", "{job}.gc", "GC pause {a}ms (young gen, heap {b}% used)"),
    ("INFO", "{job}.db", "query executed in {a}ms ({b} rows)"),
    ("DEBUG", "{job}.io", "flushed buffer ({a} KB) to disk in {b}ms"),
]

STEP_S = 0.3


@dataclass(frozen=True)
class LogSignal:
    pos: float
    level: str
    logger: str
    msg: str


@dataclass(frozen=True)
class LogLine:
    seq: int
    ts: datetime
    level: str
    logger: str
    msg: str


def _seed_int(seed: int, *parts: object) -> int:
    digest = hashlib.sha256("|".join(map(str, (seed, *parts))).encode()).digest()
    return int.from_bytes(digest[:8], "big")


def generate_log_lines(
    *,
    job_id: str,
    run_id: str,
    seed: int,
    start: datetime,
    noise_lines: int,
    signals: list[LogSignal],
    red_herrings: list[LogSignal],
) -> list[LogLine]:
    rng = random.Random(_seed_int(seed, job_id, run_id))
    total = max(noise_lines + len(signals) + len(red_herrings), 1)

    slots: dict[int, LogSignal] = {}
    for sig in [*signals, *red_herrings]:
        slot = min(max(round(sig.pos * (total - 1)), 0), total - 1)
        while slot in slots:
            slot = min(slot + 1, total - 1)
        slots[slot] = sig

    lines: list[LogLine] = []
    for seq in range(total):
        ts = start + timedelta(seconds=seq * STEP_S)
        if seq in slots:
            sig = slots[seq]
            lines.append(LogLine(seq=seq, ts=ts, level=sig.level, logger=sig.logger, msg=sig.msg))
            continue
        level, logger_tpl, msg_tpl = rng.choice(NOISE_TEMPLATES)
        logger = logger_tpl.format(job=job_id)
        msg = msg_tpl.format(a=rng.randint(1, 999), b=rng.randint(1, 99_999))
        lines.append(LogLine(seq=seq, ts=ts, level=level, logger=logger, msg=msg))

    return lines
