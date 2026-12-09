import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { api } from "@/api/client";
import type { StartRunRequest } from "@/api/types";
import { readRunDefaults } from "@/lib/defaults";
import { Button } from "@/components/ui/button";
import { Badge, statusBadgeVariant } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Label, Select } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

// §9.13.3's standard fault profiles, plus worked-example/demo-f30 from P8.6 (config/faults.yaml
// doesn't have a listing endpoint — these four are the full, stable set).
const FAULT_PROFILES = ["none", "f30", "worked-example", "demo-f30"];
const PROMPT_SETS = ["v1", "v2"];
const APPROVERS: StartRunRequest["approver"][] = ["auto", "human", "scripted"];

function StartRunDialog() {
  const [open, setOpen] = useState(false);
  const { data: scenarios } = useQuery({ queryKey: ["scenarios"], queryFn: api.scenarios });
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const [form, setForm] = useState<StartRunRequest>(() => {
    const defaults = readRunDefaults();
    return {
      scenario_id: "",
      fault_profile: defaults.faultProfile,
      healing: defaults.healing,
      prompt_set: undefined,
      approver: "auto",
      seed: 1,
    };
  });

  const startRun = useMutation({
    mutationFn: () => api.startRun(form),
    onSuccess: (res) => {
      setOpen(false);
      queryClient.invalidateQueries({ queryKey: ["runs"] });
      navigate(`/incidents/${res.thread_id}`);
    },
  });

  const scenarioOptions = useMemo(() => scenarios ?? [], [scenarios]);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        startRun.reset();
        if (next) {
          const defaults = readRunDefaults();
          setForm((f) => ({
            ...f,
            fault_profile: defaults.faultProfile,
            healing: defaults.healing,
          }));
        }
      }}
    >
      <DialogTrigger asChild>
        <Button>
          <Plus className="h-4 w-4" /> Start run
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Start a new incident run</DialogTitle>
        </DialogHeader>
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            startRun.mutate();
          }}
        >
          <div>
            <Label>Scenario</Label>
            <Select
              required
              value={form.scenario_id}
              onChange={(e) => setForm({ ...form, scenario_id: e.target.value })}
            >
              <option value="" disabled>
                Select a scenario…
              </option>
              {scenarioOptions.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.id} — {s.title} ({s.difficulty})
                </option>
              ))}
            </Select>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label>Fault profile</Label>
              <Select
                value={form.fault_profile}
                onChange={(e) => setForm({ ...form, fault_profile: e.target.value })}
              >
                {FAULT_PROFILES.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <Label>Healing</Label>
              <Select
                value={form.healing ? "on" : "off"}
                onChange={(e) => setForm({ ...form, healing: e.target.value === "on" })}
              >
                <option value="on">on</option>
                <option value="off">off</option>
              </Select>
            </div>
            <div>
              <Label>Prompt set</Label>
              <Select
                value={form.prompt_set ?? ""}
                onChange={(e) => setForm({ ...form, prompt_set: e.target.value || undefined })}
              >
                <option value="">(default)</option>
                {PROMPT_SETS.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <Label>Approver</Label>
              <Select
                value={form.approver}
                onChange={(e) =>
                  setForm({ ...form, approver: e.target.value as StartRunRequest["approver"] })
                }
              >
                {APPROVERS.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </Select>
            </div>
          </div>
          {startRun.isError && (
            <p className="text-sm text-[var(--color-status-failed)]">
              {(startRun.error as Error).message}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={!form.scenario_id || startRun.isPending}>
              {startRun.isPending ? "Starting…" : "Start run"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function IncidentsPage() {
  const [statusFilter, setStatusFilter] = useState<string>("");
  const navigate = useNavigate();
  const { data: runs, isLoading } = useQuery({
    queryKey: ["runs", statusFilter],
    queryFn: () => api.listRuns(statusFilter || undefined),
    refetchInterval: 3000,
  });

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">Incidents</h1>
        <StartRunDialog />
      </div>

      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle>All runs</CardTitle>
          <Select
            className="w-44"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            {[
              "OPEN",
              "TRIAGING",
              "DIAGNOSING",
              "PLANNING",
              "AWAITING_APPROVAL",
              "EXECUTING",
              "VERIFYING",
              "REPORTING",
              "RESOLVED",
              "ESCALATED",
              "FAILED",
            ].map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </Select>
        </CardHeader>
        <CardContent>
          {isLoading && <p className="text-sm text-[var(--color-fg-muted)]">Loading…</p>}
          {runs && runs.length === 0 && (
            <p className="text-sm text-[var(--color-fg-muted)]">
              No runs yet — start one above.
            </p>
          )}
          {runs && runs.length > 0 && (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Incident</TableHead>
                  <TableHead>Scenario</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Faults</TableHead>
                  <TableHead>Healing</TableHead>
                  <TableHead>Approver</TableHead>
                  <TableHead>Started</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {runs.map((run) => (
                  <TableRow
                    key={run.thread_id}
                    className="cursor-pointer"
                    onClick={() => navigate(`/incidents/${run.thread_id}`)}
                  >
                    <TableCell className="font-mono-ids text-xs">{run.run_id}</TableCell>
                    <TableCell>{run.scenario_id}</TableCell>
                    <TableCell>
                      <Badge variant={statusBadgeVariant(run.status)}>{run.status}</Badge>
                    </TableCell>
                    <TableCell>{run.fault_profile}</TableCell>
                    <TableCell>{run.healing ? "on" : "off"}</TableCell>
                    <TableCell>{run.approver}</TableCell>
                    <TableCell className="text-[var(--color-fg-muted)]">
                      {new Date(run.created_at).toLocaleString()}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
