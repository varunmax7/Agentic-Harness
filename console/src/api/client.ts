import type {
  AppConfig,
  ApprovalDecisionRequest,
  ApprovalRequest,
  HaltRequest,
  HaltStatus,
  RunSetDetail,
  RunSetSummary,
  RunSnapshot,
  RunSummary,
  ScenarioSummary,
  StartRunRequest,
  StartRunResponse,
} from "./types";

const BASE = "/api";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(detail);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail ?? detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  health: () => request<{ status: string }>("/health"),
  config: () => request<AppConfig>("/config"),
  scenarios: () => request<ScenarioSummary[]>("/scenarios"),

  startRun: (body: StartRunRequest) =>
    request<StartRunResponse>("/runs", { method: "POST", body: JSON.stringify(body) }),
  listRuns: (status?: string) =>
    request<RunSummary[]>(`/runs${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  getRun: (threadId: string) => request<RunSnapshot>(`/runs/${encodeURIComponent(threadId)}`),
  resumeRun: (threadId: string) =>
    request<{ accepted: boolean }>(`/runs/${encodeURIComponent(threadId)}/resume`, {
      method: "POST",
    }),

  listApprovals: (status?: string) =>
    request<ApprovalRequest[]>(
      `/approvals${status ? `?status=${encodeURIComponent(status)}` : ""}`,
    ),
  decideApproval: (approvalId: string, body: ApprovalDecisionRequest) =>
    request<{ accepted: boolean }>(`/approvals/${encodeURIComponent(approvalId)}`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listRunSets: () => request<RunSetSummary[]>("/eval/run-sets"),
  getRunSet: (runSetId: string) =>
    request<RunSetDetail>(`/eval/run-sets/${encodeURIComponent(runSetId)}`),

  getReport: async (incidentId: string): Promise<string> => {
    const res = await fetch(`${BASE}/reports/${encodeURIComponent(incidentId)}`);
    if (!res.ok) throw new ApiError(res.status, res.statusText);
    return res.text();
  },

  getHalt: () => request<HaltStatus>("/admin/halt"),
  setHalt: (body: HaltRequest) =>
    request<HaltStatus>("/admin/halt", { method: "PUT", body: JSON.stringify(body) }),
};
