import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { api } from "@/api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select } from "@/components/ui/input";
import { DEFAULT_RUN_DEFAULTS, readRunDefaults, writeRunDefaults } from "@/lib/defaults";

const FAULT_PROFILES = ["none", "f30", "worked-example", "demo-f30"];

function DefaultsPanel() {
  const [defaults, setDefaults] = useState(readRunDefaults);
  const [saved, setSaved] = useState(false);

  function save(next: typeof defaults) {
    setDefaults(next);
    writeRunDefaults(next);
    setSaved(true);
    setTimeout(() => setSaved(false), 1200);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Default fault profile &amp; healing</CardTitle>
        <CardDescription>
          Pre-fills the "Start run" dialog on the Incidents page. There's no server-side
          "default" in `roc serve` — every run is explicit — so this is remembered in your
          browser only.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex items-end gap-3">
        <div>
          <Label>Fault profile</Label>
          <Select
            className="w-44"
            value={defaults.faultProfile}
            onChange={(e) => save({ ...defaults, faultProfile: e.target.value })}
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
            className="w-28"
            value={defaults.healing ? "on" : "off"}
            onChange={(e) => save({ ...defaults, healing: e.target.value === "on" })}
          >
            <option value="on">on</option>
            <option value="off">off</option>
          </Select>
        </div>
        <Button
          variant="outline"
          onClick={() => save(DEFAULT_RUN_DEFAULTS)}
        >
          Reset
        </Button>
        {saved && <span className="text-xs text-[var(--color-status-resolved)]">Saved</span>}
      </CardContent>
    </Card>
  );
}

function HaltPanel() {
  const [reason, setReason] = useState("");
  const queryClient = useQueryClient();
  const { data: halt } = useQuery({
    queryKey: ["halt"],
    queryFn: api.getHalt,
    refetchInterval: 3000,
  });

  const setHalt = useMutation({
    mutationFn: (on: boolean) => api.setHalt({ on, reason: on ? reason : null }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["halt"] });
      setReason("");
    },
  });

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <CardTitle>HALT kill switch (I13)</CardTitle>
          {halt?.on ? (
            <Badge variant="failed">
              <ShieldAlert className="mr-1 h-3 w-3" /> ON
            </Badge>
          ) : (
            <Badge variant="resolved">
              <ShieldCheck className="mr-1 h-3 w-3" /> OFF
            </Badge>
          )}
        </div>
        <CardDescription>
          Blocks every WRITE tool call while on, regardless of approvals. Reads still happen so
          runs can escalate honestly instead of hanging.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {halt?.on ? (
          <div className="flex items-center justify-between">
            <div className="text-sm text-[var(--color-fg-muted)]">
              Set {halt.since ? new Date(halt.since).toLocaleString() : ""}
              {halt.reason && <> — {halt.reason}</>}
            </div>
            <Button variant="success" onClick={() => setHalt.mutate(false)} disabled={setHalt.isPending}>
              Unhalt
            </Button>
          </div>
        ) : (
          <div className="flex items-end gap-3">
            <div className="flex-1">
              <Label>Reason (required)</Label>
              <Input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="e.g. investigating a bad runbook change"
              />
            </div>
            <Button
              variant="destructive"
              disabled={reason.trim().length === 0 || setHalt.isPending}
              onClick={() => setHalt.mutate(true)}
            >
              Halt everything
            </Button>
          </div>
        )}
        {setHalt.isError && (
          <p className="text-sm text-[var(--color-status-failed)]">
            {(setHalt.error as Error).message}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

export function ChaosPage() {
  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-lg font-semibold">Chaos panel</h1>
      <HaltPanel />
      <DefaultsPanel />
    </div>
  );
}
