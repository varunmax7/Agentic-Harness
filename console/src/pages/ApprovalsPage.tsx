import { useState } from "react";
import { useSession } from "@/components/AuthGate";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { ApprovalRequest } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";

function ApprovalCard({ request }: { request: ApprovalRequest }) {
  // Signed in, the approver is the verified account rather than a typed string: the API
  // records the token's email and refuses a body naming anyone else (ADR 0010). Locally
  // there is no identity to take it from, so the field stays.
  const { session } = useSession();
  const signedInAs = session?.user.email ?? null;
  const [typedApprover, setTypedApprover] = useState("");
  const approver = signedInAs ?? typedApprover;
  const [comment, setComment] = useState("");
  const queryClient = useQueryClient();

  const decide = useMutation({
    mutationFn: (decision: "approved" | "rejected") =>
      api.decideApproval(request.approval_id, { decision, approver, comment: comment || null }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
    },
  });

  const canSubmit = approver.trim().length >= 2 && !decide.isPending;

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <CardTitle className="font-mono-ids">{request.approval_id}</CardTitle>
          <Badge variant="awaiting">{request.runbook_id}</Badge>
        </div>
        <p className="text-sm text-[var(--color-fg)]">{request.diagnosis_summary}</p>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div>
          <div className="mb-1 text-xs font-medium uppercase tracking-wide text-[var(--color-fg-muted)]">
            Actions
          </div>
          <ul className="flex flex-col gap-1">
            {request.actions.map((a) => (
              <li
                key={a.idempotency_key}
                className="flex items-center justify-between rounded border border-[var(--color-border)] bg-[var(--color-surface-raised)] px-3 py-1.5 text-sm"
              >
                <span>
                  <span className="font-mono-ids text-xs text-[var(--color-fg-muted)]">
                    #{a.step_index}
                  </span>{" "}
                  {a.tool}
                  <span className="ml-2 text-xs text-[var(--color-fg-muted)]">
                    {JSON.stringify(a.args)}
                  </span>
                </span>
                <Badge
                  variant={
                    a.risk === "high" ? "failed" : a.risk === "medium" ? "progress" : "neutral"
                  }
                >
                  {a.risk}
                </Badge>
              </li>
            ))}
          </ul>
        </div>

        {request.rollback && (
          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-[var(--color-fg-muted)]">
              Rollback
            </div>
            <p className="text-sm text-[var(--color-fg-muted)]">{request.rollback}</p>
          </div>
        )}

        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label>{signedInAs ? "Approving as" : "Approver name (required)"}</Label>
            {signedInAs ? (
              <div className="pt-2 font-mono-ids text-xs text-[var(--color-fg-muted)]">
                {signedInAs}
              </div>
            ) : (
              <Input
                value={typedApprover}
                onChange={(e) => setTypedApprover(e.target.value)}
              />
            )}
          </div>
          <div>
            <Label>Comment</Label>
            <Input value={comment} onChange={(e) => setComment(e.target.value)} />
          </div>
        </div>

        {decide.isError && (
          <p className="text-sm text-[var(--color-status-failed)]">
            {(decide.error as Error).message}
          </p>
        )}

        <div className="flex justify-end gap-2">
          <Button
            variant="destructive"
            disabled={!canSubmit}
            onClick={() => decide.mutate("rejected")}
          >
            Reject
          </Button>
          <Button variant="success" disabled={!canSubmit} onClick={() => decide.mutate("approved")}>
            Approve
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

export function ApprovalsPage() {
  const { data: approvals, isLoading } = useQuery({
    queryKey: ["approvals"],
    queryFn: () => api.listApprovals("pending"),
    refetchInterval: 3000,
  });

  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-lg font-semibold">Approvals inbox</h1>
      {isLoading && <p className="text-sm text-[var(--color-fg-muted)]">Loading…</p>}
      {approvals && approvals.length === 0 && (
        <Card>
          <CardContent className="py-8 text-center text-sm text-[var(--color-fg-muted)]">
            No pending approvals.
          </CardContent>
        </Card>
      )}
      <div className="flex flex-col gap-4">
        {approvals?.map((request) => (
          <ApprovalCard key={request.approval_id} request={request} />
        ))}
      </div>
    </div>
  );
}
