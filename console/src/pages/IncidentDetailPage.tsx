import { useMemo } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { api } from "@/api/client";
import { useAuditEvents } from "@/hooks/useAuditEvents";
import { Badge, statusBadgeVariant } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CopyButton } from "@/components/CopyButton";
import { GraphStepper } from "@/components/GraphStepper";
import { Markdown } from "@/lib/markdown";

const TERMINAL = new Set(["RESOLVED", "ESCALATED", "FAILED"]);

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-[var(--color-fg-muted)]">{children}</p>;
}

export function IncidentDetailPage() {
  const { threadId } = useParams<{ threadId: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const { data: snapshot, isLoading } = useQuery({
    queryKey: ["run", threadId],
    queryFn: () => api.getRun(threadId!),
    enabled: !!threadId,
    refetchInterval: (q) => (q.state.data && TERMINAL.has(q.state.data.status) ? false : 2000),
  });
  const { data: config } = useQuery({ queryKey: ["config"], queryFn: api.config });
  const { events, error: streamError } = useAuditEvents(threadId);

  const traceId = useMemo(
    () => [...events].reverse().find((e) => e.trace_id)?.trace_id,
    [events],
  );

  const resume = useMutation({
    mutationFn: () => api.resumeRun(threadId!),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["run", threadId] }),
  });

  const { data: report } = useQuery({
    queryKey: ["report", snapshot?.incident_id],
    queryFn: () => api.getReport(snapshot!.incident_id!),
    enabled: !!snapshot?.incident_id && !!snapshot.report,
    retry: false,
  });

  if (isLoading || !snapshot) {
    return <p className="text-sm text-[var(--color-fg-muted)]">Loading…</p>;
  }

  const canResume = !TERMINAL.has(snapshot.status) && snapshot.status !== "AWAITING_APPROVAL";

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-semibold">{snapshot.scenario_id}</h1>
            <Badge variant={statusBadgeVariant(snapshot.status)}>{snapshot.status}</Badge>
          </div>
          <div className="mt-1 flex items-center gap-2 text-xs text-[var(--color-fg-muted)]">
            <span className="font-mono-ids">{threadId}</span>
            <CopyButton value={threadId ?? ""} />
            {traceId && (
              <>
                <span>·</span>
                <span className="font-mono-ids">trace {traceId}</span>
                <CopyButton value={traceId} />
                {config && (
                  <a
                    href={`${config.phoenix_ui_url}`}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-[var(--color-status-open)] hover:underline"
                  >
                    Phoenix <ExternalLink className="h-3 w-3" />
                  </a>
                )}
              </>
            )}
          </div>
        </div>
        {snapshot.status === "AWAITING_APPROVAL" && (
          <Button variant="default" onClick={() => navigate("/approvals")}>
            Go to approvals inbox
          </Button>
        )}
        {canResume && (
          <Button variant="outline" onClick={() => resume.mutate()} disabled={resume.isPending}>
            {resume.isPending ? "Resuming…" : "Resume"}
          </Button>
        )}
      </div>

      <Card>
        <CardContent className="pt-4">
          <GraphStepper status={snapshot.status} />
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Section title="Evidence">
          {!snapshot.evidence?.length ? (
            <Empty>No evidence gathered yet.</Empty>
          ) : (
            <ul className="flex flex-col gap-2">
              {snapshot.evidence.map((e, i) => (
                <li
                  key={i}
                  className="rounded border border-[var(--color-border)] bg-[var(--color-surface-raised)] px-3 py-2 text-sm"
                >
                  <div className="font-mono-ids text-xs text-[var(--color-fg-muted)]">
                    {e.tool}
                    {e.digest ? ` · ${e.digest}` : ""}
                  </div>
                  <div>{e.summary}</div>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section title="Diagnosis">
          {!snapshot.diagnosis ? (
            <Empty>No diagnosis yet.</Empty>
          ) : (
            <div className="flex flex-col gap-2 text-sm">
              <div className="flex items-center gap-2">
                <Badge variant="progress">{snapshot.diagnosis.root_cause}</Badge>
                <span className="text-xs text-[var(--color-fg-muted)]">
                  confidence {Math.round(snapshot.diagnosis.confidence * 100)}%
                </span>
              </div>
              <p>{snapshot.diagnosis.summary}</p>
              <div className="text-xs text-[var(--color-fg-muted)]">
                evidence: {snapshot.diagnosis.evidence_refs.join(", ")}
              </div>
            </div>
          )}
        </Section>

        <Section title="Plan">
          {!snapshot.plan ? (
            <Empty>No plan yet.</Empty>
          ) : (
            <div className="flex flex-col gap-2 text-sm">
              <div className="text-xs text-[var(--color-fg-muted)]">
                {snapshot.plan.runbook_id} · attempt {snapshot.plan.attempt}
              </div>
              <ol className="flex flex-col gap-1">
                {snapshot.plan.steps.map((s) => (
                  <li
                    key={s.index}
                    className="rounded border border-[var(--color-border)] bg-[var(--color-surface-raised)] px-2 py-1"
                  >
                    <Badge variant={s.kind === "action" ? "escalated" : "neutral"}>{s.kind}</Badge>{" "}
                    <span className="font-mono-ids text-xs">{s.tool}</span>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </Section>

        <Section title="Approval">
          {!snapshot.approval ? (
            <Empty>No approval requested yet.</Empty>
          ) : (
            <div className="flex flex-col gap-2 text-sm">
              <div className="font-mono-ids text-xs text-[var(--color-fg-muted)]">
                {snapshot.approval.request.approval_id}
              </div>
              <p>{snapshot.approval.request.diagnosis_summary}</p>
              {snapshot.approval.decision ? (
                <Badge
                  variant={
                    snapshot.approval.decision.decision === "approved" ? "resolved" : "failed"
                  }
                >
                  {snapshot.approval.decision.decision} by {snapshot.approval.decision.approver}
                </Badge>
              ) : (
                <Badge variant="awaiting">awaiting decision</Badge>
              )}
            </div>
          )}
        </Section>

        <Section title="Executed actions">
          {!snapshot.executed_actions?.length ? (
            <Empty>No writes executed.</Empty>
          ) : (
            <ul className="flex flex-col gap-1 text-sm">
              {snapshot.executed_actions.map((a, i) => (
                <li
                  key={i}
                  className="flex items-center justify-between rounded border border-[var(--color-border)] bg-[var(--color-surface-raised)] px-2 py-1"
                >
                  <span className="font-mono-ids text-xs">{a.tool}</span>
                  <span className="flex items-center gap-1">
                    <Badge variant={a.ok ? "resolved" : "failed"}>{a.ok ? "ok" : "failed"}</Badge>
                    {a.replayed && <Badge variant="progress">replayed</Badge>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section title="Verification">
          {!snapshot.verification ? (
            <Empty>Verification hasn't run yet.</Empty>
          ) : (
            <div className="flex flex-col gap-2 text-sm">
              <Badge variant={snapshot.verification.passed ? "resolved" : "failed"}>
                {snapshot.verification.passed ? "PASS" : "FAIL"}
              </Badge>
              <ul className="flex flex-col gap-1">
                {snapshot.verification.checks.map((c, i) => (
                  <li key={i} className="flex items-center justify-between">
                    <span>{c.name}</span>
                    <Badge variant={c.passed ? "resolved" : "failed"}>
                      {c.passed ? "pass" : "fail"}
                    </Badge>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Section>
      </div>

      <Section title="Live event timeline">
        {events.length === 0 ? (
          // A failed stream used to render as "No events yet", which is the same thing the
          // UI says for a run that has not emitted anything — say which it is.
          <Empty>
            {streamError ? `Event stream unavailable: ${streamError}` : "No events yet."}
          </Empty>
        ) : (
          <ol className="flex max-h-64 flex-col gap-1 overflow-y-auto text-xs">
            {[...events].reverse().map((e) => (
              <li key={e.seq} className="flex items-center gap-2 border-b border-[var(--color-border)]/50 py-1">
                <span className="text-[var(--color-fg-muted)]">
                  {new Date(e.ts_utc).toLocaleTimeString()}
                </span>
                <span className="font-mono-ids">{e.event_type}</span>
                <span className="text-[var(--color-fg-muted)]">{e.actor}</span>
              </li>
            ))}
          </ol>
        )}
      </Section>

      {snapshot.report && (
        <Section title="Report">
          {report ? <Markdown text={report} /> : <Empty>Rendering…</Empty>}
        </Section>
      )}
    </div>
  );
}
