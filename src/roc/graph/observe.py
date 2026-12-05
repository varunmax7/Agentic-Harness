"""Agent-side observation of the §9.3.3 condition DSL.

`roc.mockenv.conditions` evaluates a condition against world internals — that is the
*grader's* view, and the agent must never use it. The `verify` node has to observe the same
conditions the way an operator would: through read tools, via the executor, with every call
audited, traced and (from P8) healed. This module is that mapping — the "observed through
(agent side)" column of the §9.3.3 table — plus the expansion of a runbook's `verification`
templates (`when`, `for_each_action`, and `{{ … }}` placeholders) into concrete conditions.

`execute`'s check steps are a different, simpler thing: a check step's `until` is a
`{field, equals}` assertion against *its own tool's* result, not a condition dict.
"""

from typing import Any

from jinja2 import Environment, StrictUndefined

from roc.harness.context import RunCtx
from roc.harness.errors import ConditionNotObservable
from roc.harness.executor import ToolExecutor

_ENV = Environment(undefined=StrictUndefined, autoescape=False)


def read_for(cond: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The read tool (and its args) through which `cond` is observable."""
    ctype = str(cond.get("type"))
    try:
        if ctype in ("file_present", "file_valid"):
            return "check_file_arrival", {
                "source": cond["source"],
                "file_type": cond["file_type"],
                "business_date": str(cond["business_date"]),
            }
        if ctype == "disk_below":
            return "query_metrics", {"target": cond["host"], "metric": "disk_used_pct"}
        if ctype in ("service_healthy", "pool_capacity_at_least"):
            return "get_service_status", {"service": cond["service"]}
        if ctype == "no_blocking_sessions":
            return "list_db_sessions", {"db": cond["db"]}
        if ctype in ("job_status", "param_max"):
            return "get_job_status", {
                "job_id": cond["job_id"],
                "business_date": str(cond["business_date"]),
            }
        if ctype == "ref_fresh":
            return "get_reference_data_status", {"dataset": cond["dataset"]}
        if ctype == "cert_valid":
            return "check_certificate", {"endpoint": cond["endpoint"]}
        if ctype == "message_absent":
            return "inspect_queue", {"queue": cond["queue"]}
        if ctype == "change_rolled_back":
            return "get_recent_changes", {}
        if ctype == "recon_clean":
            return "check_reconciliation", {"business_date": str(cond["business_date"])}
    except KeyError as exc:
        raise ConditionNotObservable(ctype, f"missing field {exc}") from exc
    raise ConditionNotObservable(ctype, "no agent-side read tool for this condition type")


def interpret(cond: dict[str, Any], result: dict[str, Any]) -> bool:
    """Does `result` (a read tool's validated output) satisfy `cond`?"""
    ctype = str(cond.get("type"))
    try:
        if ctype == "file_present":
            return bool(result.get("present"))
        if ctype == "file_valid":
            return bool(result.get("present")) and bool(result.get("checksum_ok"))
        if ctype == "disk_below":
            latest = result.get("latest")
            return latest is not None and float(latest) < float(cond["pct"])
        if ctype == "service_healthy":
            return result.get("status") == "healthy" and int(result.get("pool_in_use", 0)) < int(
                result.get("pool_max", 0)
            )
        if ctype == "pool_capacity_at_least":
            return int(result.get("pool_max", 0)) >= int(cond["n"])
        if ctype == "no_blocking_sessions":
            return not any(s.get("blocking") for s in result.get("sessions", []))
        if ctype == "job_status":
            return bool(result.get("status") == cond["status"])
        if ctype == "ref_fresh":
            return str(result.get("as_of")) >= str(cond["business_date"])
        if ctype == "cert_valid":
            return not bool(result.get("expired"))
        if ctype == "message_absent":
            return bool(result.get("head_message_id") != cond["message_id"])
        if ctype == "change_rolled_back":
            return any(
                c.get("change_id") == cond["change_id"] and c.get("rolled_back")
                for c in result.get("changes", [])
            )
        if ctype == "param_max":
            value = (result.get("params") or {}).get(cond["param"])
            return value is not None and value <= cond["max"]
        if ctype == "recon_clean":
            return result.get("unsettled_count") == 0
    except KeyError as exc:
        raise ConditionNotObservable(ctype, f"missing field {exc}") from exc
    raise ConditionNotObservable(ctype, "no agent-side interpretation for this condition type")


def observe(
    executor: ToolExecutor, ctx: RunCtx, cond: dict[str, Any]
) -> tuple[bool, str, dict[str, Any], dict[str, Any]]:
    """Call the read tool that observes `cond`. Returns (passed, tool, args, observed result)."""
    tool, args = read_for(cond)
    result = executor.call_read(tool, args, ctx)
    return interpret(cond, result), tool, args, result


def _render(value: Any, variables: dict[str, Any]) -> Any:
    if isinstance(value, str) and "{{" in value:
        return _ENV.from_string(value).render(**variables)
    return value


def _when_holds(expr: str, variables: dict[str, Any]) -> bool:
    return bool(_ENV.compile_expression(expr)(**variables))


def expand_verification(
    templates: list[dict[str, Any]],
    *,
    alert: dict[str, Any],
    plan: dict[str, Any],
    diagnosis: dict[str, Any],
    executed_actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Turn a runbook's `verification` templates into concrete condition dicts.

    `for_each_action: <tool>` repeats the template once per executed action of that tool with
    `action` bound; `when: <expression>` drops it unless the expression holds; every remaining
    `{{ … }}` string is rendered against `alert`/`plan`/`diagnosis` (and `action`).
    """
    expanded: list[dict[str, Any]] = []
    base = {"alert": alert, "plan": plan, "diagnosis": diagnosis}
    for template in templates:
        fields = {k: v for k, v in template.items() if v is not None}
        when = fields.pop("when", None)
        for_each_action = fields.pop("for_each_action", None)

        if for_each_action is not None:
            variable_sets = [
                {**base, "action": action}
                for action in executed_actions
                if action.get("tool") == for_each_action
            ]
        else:
            variable_sets = [base]

        for variables in variable_sets:
            if when is not None and not _when_holds(str(when), variables):
                continue
            expanded.append({k: _render(v, variables) for k, v in fields.items()})
    return expanded
