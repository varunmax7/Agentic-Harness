# AI incident form mapping

Maps RBI FREE-AI's **Annexure VI — AI Incident Reporting Form (Indicative Sample)**
(p.83–84 of the report, transcribed directly from the source PDF's text layer — not
paraphrased) to ROC's `IncidentReport` / `EscalationPacket` / audit fields. Per
implementation.md §9.15.3, every field the form asks for that ROC didn't already carry
was added to `ai_involvement` (see "Gaps closed" below) rather than left unmapped.

## 1. General information

| Form field | ROC field | Notes |
|---|---|---|
| Date and Time of Incident | `IncidentReport.detected_at` | ROC's synthetic alerts fire at the moment the underlying job failure is detected — there is no separate "actually occurred at" earlier than that in this environment, so incident time and detection time coincide here (see the next row). A real deployment with upstream telemetry delay would need to carry both separately. |
| Date and Time of Detection | `IncidentReport.detected_at` (= `alert.ts`) | Same field — see above. |
| Submitting Officer and Contact Details | *not captured by the system* | This form is filled by a human at submission time; ROC has no "who is filing this report" concept. The closest system fact is *who approved the run's actions* (`IncidentReport.approvals[].approver`) — not the same thing, and not a substitute. |
| Incident Reference ID | `IncidentReport.incident_id` | e.g. `INC-20261202-S01-6e84e5` — deterministic, derived from business date + scenario + run id (`roc/domain/ids.py`). |

## 2. Incident summary

| Form field | ROC field | Notes |
|---|---|---|
| Use Case Involved | `alert.job_id` / `IncidentReport.escalation.reason` (if any) | The form's checkboxes (Credit Decisioning / Fraud / Customer Support / Marketing / Others) don't fit ROC's domain — "Others: overnight batch-processing incident resolution" is the honest answer; `alert.job_id` names the specific process (e.g. `settlement_batch`). |
| Model Used | `ai_involvement.models_served` | **Gap closed** (this phase): previously only tracked per evaluation run (`roc.eval.matrix`), not on the report itself. `write_report` now queries the same `llm_called` audit events directly, so every report — not just eval runs — lists every model id that actually answered a call, which can differ from what was requested if it fell back (see `ai_involvement.llm_mode`/`prompt_set` for the rest of the model context). |
| Is Third-Party Vendor Involved? | `ai_involvement.models_served` (vendor is encoded in the model id, e.g. `gemini/…` vs a different vendor's id) | `primary`/`secondary` are deliberately different vendors (`config/models.yaml`) — if `models_served` contains more than one vendor prefix, a fallback crossed vendors. |
| Brief Description of Incident | `IncidentReport.narrative.summary` + `.root_cause_explanation` | What the alert said happened, and the diagnosed root cause explanation — both LLM-written from harness-supplied facts, never from the LLM's own invention (the facts block is built from `alert`/`diagnosis`/`plan`/`executed_actions`, not asked of the model). |
| Affected Stakeholders | *not modeled; always "Internal" in this environment* | ROC's scope is internal settlement operations — see `ai_system_inventory_card.md`'s "Purpose and scope". A real deployment touching customer-facing systems would need this as a real field. |
| Estimated Impact | `alert.severity` | e.g. `P1` — ROC's severities come from the alerting system, not from the agent's own judgement. |

## 3. Additional information

| Form field | ROC field | Notes |
|---|---|---|
| Preliminary Root Cause | `IncidentReport.root_cause` + `.narrative.root_cause_explanation` | `root_cause` is the typed `RootCause` enum value (e.g. `LATE_INPUT_FILE`); the explanation is the narrative's prose version of the same fact. |
| Immediate Response Actions taken | `IncidentReport.actions` (executed) + `.healing_summary` (retries/repairs/fallbacks/breaker opens) + `.escalation.tried` (if escalated) | The form's examples ("model disabled, alerts raised, affected users notified") map to ROC's `notify` tool calls and, for a HALT-triggered incident, the HALT event itself in the audit log. |
| Current Status Update | `IncidentReport.outcome` (`RESOLVED`/`ESCALATED`) — or, for a run still in flight, `IncidentState.status` (non-terminal = "Ongoing") | A report only exists once a run reaches `write_report`, i.e. once it's no longer "Ongoing" in the form's sense — an in-flight run's status is read via `roc state show <thread_id>` or the console's incident detail page instead. |

## Gaps closed (per §9.15.3's instruction to add missing fields rather than leave them unmapped)

- **`ai_involvement.models_served`** — added in this phase (`roc/graph/nodes/outcome.py`,
  `tests/unit/graph/nodes/test_outcome.py::test_write_report_ai_involvement_lists_every_model_actually_served`).
  Every report now carries this directly; `docs/schemas/IncidentReport.schema.json`
  regenerated (no shape change — `ai_involvement` is `dict[str, Any]` by design, since its
  keys are expected to grow exactly like this).

## Deliberately not added

- **"Whether the AI proposed the faulty action"** — tempting to add as a single boolean,
  but a synthetic yes/no here would be more misleading than useful: for an `ESCALATED`
  run, `IncidentReport.escalation.reason` already distinguishes causes where the agent's
  own output was the problem (`NO_RUNBOOK_MATCH`, `PLAN_INVALID`, `LOW_CONFIDENCE`) from
  causes that are environmental (`REQUIRED_TOOL_UNAVAILABLE`, `BUDGET_EXCEEDED`,
  `HALTED`). A reviewer filling out this form should read the reason rather than trust a
  derived boolean that collapses that distinction.
- **Submitting officer** — see the table above; this is who files the *regulatory* report,
  a step downstream of anything ROC itself produces, and shouldn't be invented as a system
  field.
