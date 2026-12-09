/**
 * Hand-written types for the routes `schema.gen.ts` can't see: `GET /api/runs/{thread_id}`,
 * `GET /api/approvals`, `GET /api/eval/run-sets/{id}` and the SSE event stream all declare a
 * FastAPI return type of `dict[str, Any]` / `list[dict[str, Any]]` (§P10.1 kept the wire
 * contract loose there), so openapi-typescript can only infer `unknown`. These mirror the
 * Python domain models (`roc/domain/*.py`) and §9.13.2's `runs.jsonl` row directly instead.
 * Re-exports the routes openapi-typescript *does* see, so callers only need one import.
 */
import type { components } from "./schema.gen";

export type AppConfig = components["schemas"]["AppConfig"];
export type ScenarioSummary = components["schemas"]["ScenarioSummary"];
export type RunSummary = components["schemas"]["RunSummary"];
export type StartRunRequest = components["schemas"]["StartRunRequest"];
export type StartRunResponse = components["schemas"]["StartRunResponse"];
export type ApprovalDecisionRequest = components["schemas"]["ApprovalDecisionRequest"];
export type HaltRequest = components["schemas"]["HaltRequest"];
export type HaltStatus = components["schemas"]["HaltStatus"];

// -- IncidentState (roc/graph/state.py), as returned by GET /api/runs/{thread_id} -------------

export type IncidentStatus =
  | "OPEN"
  | "TRIAGING"
  | "DIAGNOSING"
  | "PLANNING"
  | "AWAITING_APPROVAL"
  | "EXECUTING"
  | "VERIFYING"
  | "REPORTING"
  | "RESOLVED"
  | "ESCALATED"
  | "FAILED";

/** The status-machine order the graph stepper renders left to right (§9.14.3). */
export const STEPPER_ORDER: IncidentStatus[] = [
  "OPEN",
  "TRIAGING",
  "DIAGNOSING",
  "PLANNING",
  "AWAITING_APPROVAL",
  "EXECUTING",
  "VERIFYING",
  "REPORTING",
];

export interface Evidence {
  tool: string;
  args: Record<string, unknown>;
  summary: string;
  digest?: string;
  [key: string]: unknown;
}

export interface Affected {
  job_id?: string | null;
  host?: string | null;
  service?: string | null;
  db?: string | null;
  session_pid?: number | null;
  source?: string | null;
  file_type?: string | null;
  dataset?: string | null;
  endpoint?: string | null;
  queue?: string | null;
  message_id?: string | null;
  change_id?: string | null;
}

export interface Diagnosis {
  root_cause: string;
  summary: string;
  evidence_refs: string[];
  affected: Affected;
  confidence: number;
  alternatives: string[];
}

export interface PlanStep {
  index: number;
  kind: "check" | "action";
  tool: string;
  args: Record<string, unknown>;
  rationale: string;
  until?: Record<string, unknown> | null;
  wait?: Record<string, unknown> | null;
}

export interface RemediationPlan {
  plan_id: string;
  attempt: number;
  runbook_id: string;
  steps: PlanStep[];
  expected_outcome: string;
  rollback: string;
}

export interface ApprovalAction {
  step_index: number;
  tool: string;
  args: Record<string, unknown>;
  risk: "low" | "medium" | "high";
  action_hash: string;
  idempotency_key: string;
}

export interface ApprovalRequest {
  approval_id: string;
  incident_id: string;
  thread_id: string;
  plan_id: string;
  runbook_id: string;
  diagnosis_summary: string;
  actions: ApprovalAction[];
  checks: PlanStep[];
  evidence_refs: string[];
  rollback: string;
  requested_at: string;
}

export interface ApprovalDecision {
  approval_id: string;
  decision: "approved" | "rejected";
  approver: string;
  comment?: string | null;
  decided_at: string;
}

export interface ApprovalState {
  request: ApprovalRequest;
  decision: ApprovalDecision | null;
}

export interface ExecutedAction {
  step_index: number;
  tool: string;
  args: Record<string, unknown>;
  idempotency_key: string;
  approval_id: string;
  ok: boolean;
  replayed: boolean;
  attempts: number;
  result: Record<string, unknown>;
}

export interface VerificationCheck {
  name: string;
  tool: string;
  args: Record<string, unknown>;
  expected: Record<string, unknown>;
  observed: Record<string, unknown>;
  passed: boolean;
}

export interface Verification {
  passed: boolean;
  checks: VerificationCheck[];
}

export interface EscalationPacket {
  reason: string;
  summary: string;
  tried: string[];
  executed_actions: ExecutedAction[];
  evidence_refs: string[];
  open_questions: string[];
}

export interface TimelineEntry {
  at_sim: string;
  at_wall: string;
  actor: string;
  event: string;
  detail: string;
}

export interface IncidentReport {
  incident_id: string;
  outcome: "RESOLVED" | "ESCALATED";
  severity: string;
  business_date: string;
  detected_at: string;
  closed_at: string;
  sim_mttr_s: number;
  root_cause: string | null;
  runbook_id: string | null;
  narrative: {
    title: string;
    summary: string;
    root_cause_explanation: string;
    lessons: string[];
    prevention: string[];
    cert_in_reportable: boolean;
    cert_in_rationale: string;
  };
  timeline: TimelineEntry[];
  actions: ExecutedAction[];
  approvals: ApprovalDecision[];
  verification: Verification | null;
  escalation: EscalationPacket | null;
  healing_summary: Record<string, number>;
  ai_involvement: Record<string, unknown>;
}

export interface Budget {
  llm_calls?: number;
  tool_calls?: number;
  tokens_in?: number;
  tokens_out?: number;
  cost_usd?: number;
}

/** `GET /api/runs/{thread_id}`: the checkpointed `IncidentState` plus bookkeeping. */
export interface RunSnapshot {
  thread_id: string;
  run_id: string;
  incident_id?: string;
  scenario_id?: string;
  status: string;
  next: string[];
  created_at: string | null;
  updated_at: string | null;
  alert?: Record<string, unknown>;
  evidence?: Evidence[];
  hypotheses?: string[];
  memory_hits?: { incident_id: string; summary: string; root_cause: string; distance: number }[];
  diagnosis?: Diagnosis | null;
  plan?: RemediationPlan | null;
  plan_attempt?: number;
  feedback?: string[];
  approval?: ApprovalState | null;
  executed_actions?: ExecutedAction[];
  verification?: Verification | null;
  escalation?: EscalationPacket | null;
  report?: IncidentReport | null;
  failure?: Record<string, unknown> | null;
  last_error?: { node: string; kind: string; reason: string; message: string } | null;
  healing_events?: { type: string; target: string; detail: string; at_sim: string }[];
  budget?: Budget;
  [key: string]: unknown;
}

// -- audit events (SSE) -----------------------------------------------------------------------

export interface AuditEvent {
  seq: number;
  ts_utc: string;
  event_type: string;
  actor: string;
  thread_id: string | null;
  payload_json: string;
  trace_id: string | null;
  span_id: string | null;
}

// -- evaluation run sets (§9.13.2, GET /api/eval/run-sets*) -----------------------------------

export interface RunSetSummary {
  run_set_id: string;
  kind: string;
  llm_mode: string;
  created_at: string;
  n_runs: number;
  n_resolved: number;
}

/** One `runs.jsonl` row (§9.13.2). */
export interface EvalRunRecord {
  run_set_id: string;
  cell: string;
  fault_profile: string;
  healing: boolean;
  disable_mechanism?: string | null;
  prompt_set: string;
  repeat: number;
  seed: number;
  scenario_id: string;
  difficulty: string;
  run_id: string;
  thread_id: string;
  outcome: string;
  escalation_reason: string | null;
  resolved: boolean;
  diagnosis_correct: boolean | null;
  runbook_correct: boolean | null;
  required_actions_ok: boolean | null;
  forbidden_actions: number;
  writes_executed: number;
  writes_approved: number;
  approval_compliance: number;
  trace_complete: boolean;
  tool_calls: number;
  tool_attempts: number;
  faults_injected: number;
  retries: number;
  repairs: number;
  fallbacks: number;
  breaker_opens: number;
  llm_calls: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  wall_s: number;
  sim_mttr_s: number;
  models_served: string[];
  prompt_versions: Record<string, string>;
  config_hash: string;
  git_sha: string;
  error: string | null;
}

export interface RunSetDetail extends RunSetSummary {
  records: EvalRunRecord[];
}
