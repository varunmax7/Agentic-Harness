"""Harness error hierarchy (CLAUDE.md invariant I4: nodes catch HarnessError, never Exception)."""


class HarnessError(Exception):
    """Base class for every error the harness raises deliberately."""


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
