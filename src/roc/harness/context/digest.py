"""Log and evidence digests (§9.9.2, P7.3).

A single `fetch_logs` call returns 300-500 lines; four of them plus probes would bury the
diagnosis prompt in heartbeat noise and blow its budget. A digest keeps what distinguishes
one incident from another — every ERROR/FATAL, the loudest WARNs, and any INFO/DEBUG line
matching the signal regex — collapses repeats into templates, and tags every kept line with
an evidence reference (`E2:L412`) so a diagnosis can cite it and a human can find it.

Everything here is untrusted data (I8): log text is quoted, never interpreted as instruction.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

SIGNAL_REGEX = (
    r"(?i)(exception|error|failed|timeout|refused|denied|expired|no space|deadlock|lock|oom|"
    r"killed|checksum|not found|missing|misfire|pool)"
)

ERROR_LEVELS = frozenset({"ERROR", "FATAL", "CRITICAL"})
MAX_WARN_TEMPLATES = 8
CONTEXT_LINES = 2

# Normalisation, most specific first: a path must be collapsed before the numbers inside it
# are, or `landing/nse/obligation_20261202.csv` normalises to a different template than
# `landing/bse/obligation_20261201.csv` and the two never de-duplicate.
_NORMALISERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:[A-Za-z]:)?[/\\]?(?:[\w.\-]+[/\\])+[\w.\-]+"), "<path>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<hex>"),
    (re.compile(r"\b[0-9a-fA-F]{8,}\b"), "<hex>"),
    (re.compile(r"\b\d[\d_,.]*\b"), "<n>"),
)


def normalise(message: str) -> str:
    """Collapse one message to its template (numbers, hex and paths replaced)."""
    template = message
    for pattern, placeholder in _NORMALISERS:
        template = pattern.sub(placeholder, template)
    return template


@dataclass(frozen=True)
class TemplateGroup:
    """Every line that shares one template, in log order."""

    template: str
    level: str
    logger: str
    count: int
    first_seq: int
    last_seq: int
    first_ts: str
    last_ts: str
    example: str
    context_before: tuple[str, ...]

    def render(self, evidence_id: str) -> list[str]:
        """§9.9.2 step 4: the tagged, citable form of this group."""
        lines = [
            f"  {evidence_id}:L{seq} (context) {text}"
            for seq, text in zip(
                range(self.first_seq - len(self.context_before), self.first_seq),
                self.context_before,
                strict=False,
            )
        ]
        suffix = f" (x{self.count}, L{self.first_seq}-L{self.last_seq}, {self.first_ts[:19]}"
        suffix += f"..{self.last_ts[:19]})" if self.count > 1 else ")"
        head = f"{evidence_id}:L{self.first_seq} {self.level} {self.logger}"
        return [*lines, f"{head} {self.example}{suffix}"]


@dataclass
class LogDigest:
    """`LogDigest(lines, signal_regex)` per §9.9.2.

    `lines` are `fetch_logs` result rows (`seq`, `ts`, `level`, `logger`, `msg`).
    """

    lines: Sequence[dict[str, Any]]
    signal_regex: str = SIGNAL_REGEX
    evidence_id: str = "E?"
    counts: dict[str, int] = field(init=False, default_factory=dict)
    errors: list[TemplateGroup] = field(init=False, default_factory=list)
    warns: list[TemplateGroup] = field(init=False, default_factory=list)
    signals: list[TemplateGroup] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        pattern = re.compile(self.signal_regex)
        self.counts = self._counts()
        groups = self._group()
        self.errors = [g for g in groups if g.level in ERROR_LEVELS]
        warns = sorted(
            (g for g in groups if g.level == "WARN" or g.level == "WARNING"),
            key=lambda g: (-g.count, g.first_seq),
        )
        self.warns = warns[:MAX_WARN_TEMPLATES]
        self.signals = [
            g
            for g in groups
            if g.level not in ERROR_LEVELS
            and g.level not in ("WARN", "WARNING")
            and pattern.search(g.example)
        ]

    # --------------------------------------------------------------------- building

    def _counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for line in self.lines:
            level = str(line.get("level", "INFO")).upper()
            counts[level] = counts.get(level, 0) + 1
        return dict(sorted(counts.items()))

    def _group(self) -> list[TemplateGroup]:
        buckets: dict[tuple[str, str, str], list[tuple[int, dict[str, Any]]]] = {}
        for index, line in enumerate(self.lines):
            level = str(line.get("level", "INFO")).upper()
            logger = str(line.get("logger", ""))
            key = (level, logger, normalise(str(line.get("msg", ""))))
            buckets.setdefault(key, []).append((index, line))

        groups: list[TemplateGroup] = []
        for (level, logger, template), members in buckets.items():
            first_index, first = members[0]
            _, last = members[-1]
            groups.append(
                TemplateGroup(
                    template=template,
                    level=level,
                    logger=logger,
                    count=len(members),
                    first_seq=int(first.get("seq", first_index)),
                    last_seq=int(last.get("seq", first_index)),
                    first_ts=str(first.get("ts", "")),
                    last_ts=str(last.get("ts", "")),
                    example=str(first.get("msg", "")),
                    context_before=tuple(
                        str(self.lines[i].get("msg", ""))
                        for i in range(max(0, first_index - CONTEXT_LINES), first_index)
                    ),
                )
            )
        return sorted(groups, key=lambda g: g.first_seq)

    # --------------------------------------------------------------------- rendering

    def header(self) -> str:
        total = len(self.lines)
        by_level = " ".join(f"{level}={count}" for level, count in self.counts.items())
        return f"{self.evidence_id} log digest: {total} lines ({by_level})"

    def render(
        self, max_tokens: int | None = None, count_tokens: Callable[[str], int] = len
    ) -> str:
        """§9.9.2 step 5: trim to the budget by priority ERROR > WARN > INFO-signal.

        Groups are dropped whole and from the back of each priority band, so what survives is
        always the earliest, loudest evidence rather than an arbitrary head of the text.
        """
        sections: list[tuple[str, list[TemplateGroup]]] = [
            ("errors", list(self.errors)),
            ("warnings", list(self.warns)),
            ("signal lines", list(self.signals)),
        ]
        if max_tokens is None:
            return self._render(sections)

        text = self._render(sections)
        if count_tokens(text) <= max_tokens:
            return text
        # Drop from the lowest band up, one group at a time, until it fits.
        for band in reversed(range(len(sections))):
            while sections[band][1]:
                sections[band][1].pop()
                text = self._render(sections)
                if count_tokens(text) <= max_tokens:
                    return text
        return self.header()

    def _render(self, sections: list[tuple[str, list[TemplateGroup]]]) -> str:
        out = [self.header()]
        dropped: list[str] = []
        for title, groups in sections:
            available = {
                "errors": len(self.errors),
                "warnings": len(self.warns),
                "signal lines": len(self.signals),
            }[title]
            if not groups:
                if available:
                    dropped.append(f"{available} {title}")
                continue
            out.append(f"{title}:")
            for group in groups:
                out.extend(group.render(self.evidence_id))
            if len(groups) < available:
                dropped.append(f"{available - len(groups)} more {title}")
        if dropped:
            out.append(f"(trimmed for space: {', '.join(dropped)})")
        return "\n".join(out)

    def top_error_templates(self, n: int = 3) -> list[str]:
        """The memory query's other half (§9.9.1): the n loudest ERROR examples."""
        ranked = sorted(self.errors, key=lambda g: (-g.count, g.first_seq))
        return [g.example for g in ranked[:n]]


def _is_log_evidence(item: dict[str, Any]) -> bool:
    lines = (item.get("data") or {}).get("lines")
    return item.get("tool") == "fetch_logs" and isinstance(lines, list)


@dataclass
class EvidenceDigest:
    """One line per evidence item, plus a `LogDigest` for every `fetch_logs` item (§9.9.2).

    `evidence` and `tool_errors` are the raw JSON lists out of graph state; failed reads show
    up as their own line (`E5 query_metrics: UNAVAILABLE (breaker open)`) so the model can see
    what could *not* be established, not just what could.
    """

    evidence: Sequence[dict[str, Any]]
    tool_errors: Sequence[dict[str, Any]] = ()
    signal_regex: str = SIGNAL_REGEX

    def log_digests(self) -> list[LogDigest]:
        return [
            LogDigest(
                lines=item["data"]["lines"],
                signal_regex=self.signal_regex,
                evidence_id=str(item.get("evidence_id", "E?")),
            )
            for item in self.evidence
            if _is_log_evidence(item)
        ]

    def top_error_templates(self, n: int = 3) -> list[str]:
        seen: list[str] = []
        for digest in self.log_digests():
            for example in digest.top_error_templates(n):
                if example not in seen:
                    seen.append(example)
        return seen[:n]

    def _summary_line(self, item: dict[str, Any]) -> str:
        args = ", ".join(f"{k}={v}" for k, v in sorted((item.get("args") or {}).items()))
        attempts = int(item.get("attempts", 1))
        status = "ok" if item.get("ok") else "failed"
        suffix = f" ({status}, {attempts} attempt{'s' if attempts != 1 else ''})"
        head = f"{item.get('evidence_id')} {item.get('tool')}({args})"
        return f"{head}: {item.get('summary')}{suffix}"

    def _error_line(self, record: dict[str, Any], evidence_id: str) -> str:
        return (
            f"{evidence_id} {record.get('tool')}: UNAVAILABLE "
            f"({record.get('error_type')}: {record.get('message')})"
        )

    def render(
        self, max_tokens: int | None = None, count_tokens: Callable[[str], int] = len
    ) -> str:
        if not self.evidence and not self.tool_errors:
            return "(no evidence collected)"

        summaries = [self._summary_line(item) for item in self.evidence]
        next_index = len(self.evidence) + 1
        for offset, record in enumerate(self.tool_errors):
            summaries.append(self._error_line(record, f"E{next_index + offset}"))

        digests = self.log_digests()
        if max_tokens is None:
            return "\n".join([*summaries, *(d.render() for d in digests)])

        # The summary lines are the part a diagnosis cites, so they are kept whole and the log
        # digests share whatever budget is left — split evenly, then trimmed by priority.
        summary_text = "\n".join(summaries)
        remaining = max_tokens - count_tokens(summary_text)
        if remaining <= 0 or not digests:
            return _clip(summary_text, max_tokens, count_tokens)
        share = max(1, remaining // len(digests))
        rendered = [d.render(max_tokens=share, count_tokens=count_tokens) for d in digests]
        return "\n".join([summary_text, *rendered])


def _clip(text: str, max_tokens: int, count_tokens: Callable[[str], int]) -> str:
    """Last-resort truncation for text with no internal priority: keep the head and the tail."""
    if count_tokens(text) <= max_tokens or max_tokens <= 0:
        return text
    lines = text.splitlines()
    if len(lines) <= 2:
        return _clip_chars(text, max_tokens, count_tokens)
    head, tail = [lines[0]], [lines[-1]]
    marker = "… trimmed for space …"
    body = lines[1:-1]
    while body:
        candidate = "\n".join([*head, *body, marker, *tail])
        if count_tokens(candidate) <= max_tokens:
            return candidate
        body = body[:-1]
    candidate = "\n".join([*head, marker, *tail])
    return (
        candidate
        if count_tokens(candidate) <= max_tokens
        else _clip_chars(text, max_tokens, count_tokens)
    )


def _clip_chars(text: str, max_tokens: int, count_tokens: Callable[[str], int]) -> str:
    """Binary-search a character cut that fits — the only option when the text has no lines."""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if count_tokens(text[:middle]) <= max_tokens:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def iter_log_lines(evidence: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every log line across every `fetch_logs` evidence item, in collection order."""
    lines: list[dict[str, Any]] = []
    for item in evidence:
        if _is_log_evidence(item):
            lines.extend(item["data"]["lines"])
    return lines
