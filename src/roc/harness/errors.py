"""Harness error hierarchy (CLAUDE.md invariant I4: nodes catch HarnessError, never Exception)."""

from typing import Any


class HarnessError(Exception):
    """Base class for every error the harness raises deliberately."""

    def to_state(self, *, node: str) -> dict[str, Any]:
        """The ``last_error`` shape the P5.2 node wrapper stores in graph state."""
        return {
            "node": node,
            "kind": type(self).__name__,
            "reason": type(self).__name__,
            "message": str(self),
        }


class UnapprovedWrite(HarnessError):
    """A write step was attempted without a matching approved action hash."""

    def __init__(self, tool: str) -> None:
        super().__init__(f"write blocked: {tool} has no approval for its current action hash")
        self.tool = tool


class Halted(HarnessError):
    """var/HALT exists; all writes are refused (invariant I13)."""

    def __init__(self) -> None:
        super().__init__("writes refused: var/HALT is set")


class ToolArgsInvalid(HarnessError):
    """A tool was called with args that fail its ArgsModel validation."""

    def __init__(self, tool: str, detail: str) -> None:
        super().__init__(f"invalid args for {tool}: {detail}")
        self.tool = tool


class ToolResultInvalid(HarnessError):
    """A tool returned a result that fails its ResultModel validation."""

    def __init__(self, tool: str, detail: str) -> None:
        super().__init__(f"invalid result from {tool}: {detail}")
        self.tool = tool


class ApprovalNotFound(HarnessError):
    """record_decision() was called for an approval that was never requested."""

    def __init__(self, approval_id: str) -> None:
        super().__init__(f"approval not requested: {approval_id}")
        self.approval_id = approval_id


class AuditTampered(HarnessError):
    """audit_events.verify() found a broken hash link."""

    def __init__(self, seq: int) -> None:
        super().__init__(f"audit log tampered at seq={seq}")
        self.seq = seq


class BudgetExceeded(HarnessError):
    """A node wrapper's pre-flight budget check found a counter over its configured limit."""

    def __init__(self, resource: str, used: float, limit: float) -> None:
        super().__init__(f"budget exceeded: {resource} {used}/{limit}")
        self.resource = resource
        self.used = used
        self.limit = limit


class RunbookViolation(HarnessError):
    """The executor's defense-in-depth re-check found a write step the runbook disallows."""

    def __init__(self, runbook_id: str, tool: str, detail: str) -> None:
        super().__init__(f"{runbook_id}: {tool} not allowed: {detail}")
        self.runbook_id = runbook_id
        self.tool = tool


class InvalidAlert(HarnessError):
    """`intake` received an alert dict that fails `roc.domain.alert.Alert` validation."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"invalid alert: {detail}")


class RequiredToolUnavailable(HarnessError):
    """`gather_evidence`'s base sweep could not complete a tool in `evidence.required_tools`."""

    def __init__(self, tool: str, detail: str) -> None:
        super().__init__(f"required tool unavailable: {tool}: {detail}")
        self.tool = tool


class NoRunbookMatch(HarnessError):
    """No runbook fits the diagnosis, or the plan names a runbook that does not exist."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"no runbook match: {detail}")


class PreconditionTimeout(HarnessError):
    """A plan check step's `until` condition never held within its `wait` window."""

    def __init__(self, tool: str, polls: int, detail: str) -> None:
        super().__init__(f"precondition timeout: {tool} after {polls} polls: {detail}")
        self.tool = tool
        self.polls = polls


class ConditionNotObservable(HarnessError):
    """A §9.3.3 condition cannot be observed through a read tool (unknown type / missing field)."""

    def __init__(self, condition_type: str, detail: str) -> None:
        super().__init__(f"condition {condition_type!r} not observable: {detail}")
        self.condition_type = condition_type


class MemoryUnavailable(HarnessError):
    """Long-term memory could not be read or written (§9.9.1).

    Never fatal by itself: `recall_memory`'s node contract is to degrade to no hints, and
    `write_report` records the failed upsert rather than losing a finished report over it.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(f"memory unavailable: {detail}")


class ContextOverflow(HarnessError):
    """Must-keep context sections alone exceed the prompt's token budget (§9.9.3 step 3)."""

    def __init__(self, prompt_id: str, tokens: int, budget: int, sections: list[str]) -> None:
        super().__init__(
            f"{prompt_id}: must-keep sections need {tokens} tokens, budget is {budget} "
            f"({', '.join(sections)})"
        )
        self.prompt_id = prompt_id
        self.tokens = tokens
        self.budget = budget
        self.sections = sections


class ToolTimeout(HarnessError):
    """A tool call timed out: a real deadline or a §9.6.3 TIMEOUT/WRITE_TIMEOUT_* fault.
    Retryable."""

    def __init__(self, tool: str) -> None:
        super().__init__(f"{tool} timed out")
        self.tool = tool


class ToolUnavailable(HarnessError):
    """A tool call failed with a transient server error (§9.6.3 TRANSIENT_5XX /
    SUSTAINED_OUTAGE). Retryable."""

    def __init__(self, tool: str, status_code: int) -> None:
        super().__init__(f"{tool} unavailable: HTTP {status_code}")
        self.tool = tool
        self.status_code = status_code


class ToolRateLimited(HarnessError):
    """A tool call was rate-limited (§9.6.3 RATE_LIMIT_429). Retryable, honouring
    `retry_after_s`."""

    def __init__(self, tool: str, retry_after_s: int) -> None:
        super().__init__(f"{tool} rate limited: retry after {retry_after_s}s")
        self.tool = tool
        self.retry_after_s = retry_after_s


class ToolMalformedResponse(HarnessError):
    """A tool's response could not be validated (§9.6.3 MALFORMED_PAYLOAD /
    TRUNCATED_PAYLOAD). Retryable."""

    def __init__(self, tool: str, detail: str) -> None:
        super().__init__(f"{tool} returned a malformed response: {detail}")
        self.tool = tool


class CircuitOpen(HarnessError):
    """§9.11.3: the per-(run, tool) circuit breaker is OPEN; the call failed fast with no
    fault draw consumed."""

    def __init__(self, tool: str) -> None:
        super().__init__(f"circuit open for {tool}")
        self.tool = tool
