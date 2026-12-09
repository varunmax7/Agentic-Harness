import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "@/api/client";
import type { EvalRunRecord } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { mcnemarExactFromPairs, wilsonInterval } from "@/lib/stats";
import { cn } from "@/lib/utils";

const CELL_ORDER = ["f0-on", "f0-off", "f30-on", "f30-off"];

function groupBy<T, K extends string>(items: T[], key: (item: T) => K): Record<K, T[]> {
  const out = {} as Record<K, T[]>;
  for (const item of items) {
    const k = key(item);
    (out[k] ??= []).push(item);
  }
  return out;
}

function MatrixTile({ cell, rows }: { cell: string; rows: EvalRunRecord[] }) {
  const n = rows.length;
  const resolved = rows.filter((r) => r.resolved).length;
  const interval = wilsonInterval(resolved, n);
  return (
    <Card>
      <CardHeader>
        <CardTitle className="font-mono-ids">{cell}</CardTitle>
      </CardHeader>
      <CardContent>
        <div className="text-2xl font-semibold">
          {resolved}/{n}
        </div>
        <div className="mt-1 h-2 w-full overflow-hidden rounded-full bg-[var(--color-surface-raised)]">
          <div
            className="h-full bg-[var(--color-status-resolved)]"
            style={{ width: `${interval.point * 100}%` }}
          />
        </div>
        <div className="mt-1 text-xs text-[var(--color-fg-muted)]">
          95% CI [{(interval.low * 100).toFixed(0)}%, {(interval.high * 100).toFixed(0)}%]
        </div>
      </CardContent>
    </Card>
  );
}

function Uplift({ byCell }: { byCell: Record<string, EvalRunRecord[]> }) {
  const on = byCell["f30-on"];
  const off = byCell["f30-off"];
  if (!on?.length || !off?.length) return null;

  const onBySid = new Map(on.map((r) => [r.scenario_id, r.resolved]));
  const offBySid = new Map(off.map((r) => [r.scenario_id, r.resolved]));
  const common = [...onBySid.keys()].filter((s) => offBySid.has(s));
  if (common.length === 0) return null;

  const onRate = common.filter((s) => onBySid.get(s)).length / common.length;
  const offRate = common.filter((s) => offBySid.get(s)).length / common.length;
  const p = mcnemarExactFromPairs(
    common.map((s) => !!onBySid.get(s)),
    common.map((s) => !!offBySid.get(s)),
  );

  return (
    <Card>
      <CardHeader>
        <CardTitle>Uplift (f30-on − f30-off)</CardTitle>
      </CardHeader>
      <CardContent className="text-sm">
        <div>
          f30-on: <strong>{(onRate * 100).toFixed(1)}%</strong> · f30-off:{" "}
          <strong>{(offRate * 100).toFixed(1)}%</strong>
        </div>
        <div className="mt-1">
          Uplift: <strong>{((onRate - offRate) * 100).toFixed(1)} pts</strong> (n={common.length})
        </div>
        <div className="mt-1 text-[var(--color-fg-muted)]">
          McNemar exact p-value: {p.toFixed(4)}
        </div>
      </CardContent>
    </Card>
  );
}

function OutcomeBars({ byCell }: { byCell: Record<string, EvalRunRecord[]> }) {
  const data = Object.keys(byCell)
    .sort((a, b) => CELL_ORDER.indexOf(a) - CELL_ORDER.indexOf(b))
    .map((cell) => {
      const rows = byCell[cell];
      return {
        cell,
        resolved: rows.filter((r) => r.outcome === "RESOLVED").length,
        escalated: rows.filter((r) => r.outcome === "ESCALATED").length,
        failed: rows.filter((r) => r.outcome === "FAILED").length,
      };
    });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Outcomes per cell</CardTitle>
      </CardHeader>
      <CardContent style={{ height: 260 }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
            <XAxis dataKey="cell" stroke="var(--color-fg-muted)" fontSize={12} />
            <YAxis stroke="var(--color-fg-muted)" fontSize={12} allowDecimals={false} />
            <Tooltip
              contentStyle={{
                background: "var(--color-surface-raised)",
                border: "1px solid var(--color-border)",
              }}
            />
            <Legend />
            <Bar dataKey="resolved" stackId="o" fill="var(--color-status-resolved)" />
            <Bar dataKey="escalated" stackId="o" fill="var(--color-status-escalated)" />
            <Bar dataKey="failed" stackId="o" fill="var(--color-status-failed)" />
          </BarChart>
        </ResponsiveContainer>
      </CardContent>
    </Card>
  );
}

function Heatmap({ records }: { records: EvalRunRecord[] }) {
  const cells = [...new Set(records.map((r) => r.cell))].sort(
    (a, b) => CELL_ORDER.indexOf(a) - CELL_ORDER.indexOf(b),
  );
  const scenarios = [...new Set(records.map((r) => r.scenario_id))].sort();
  const lookup = new Map(records.map((r) => [`${r.scenario_id}:${r.cell}`, r.resolved]));

  return (
    <Card>
      <CardHeader>
        <CardTitle>Scenario × cell</CardTitle>
      </CardHeader>
      <CardContent>
        <div className="overflow-x-auto">
          <table className="border-collapse text-xs">
            <thead>
              <tr>
                <th className="p-1 text-left text-[var(--color-fg-muted)]">scenario</th>
                {cells.map((c) => (
                  <th key={c} className="p-1 text-[var(--color-fg-muted)]">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {scenarios.map((sid) => (
                <tr key={sid}>
                  <td className="p-1 font-mono-ids text-[var(--color-fg-muted)]">{sid}</td>
                  {cells.map((c) => {
                    const resolved = lookup.get(`${sid}:${c}`);
                    return (
                      <td key={c} className="p-1">
                        <div
                          className={cn(
                            "h-5 w-10 rounded",
                            resolved === undefined && "bg-[var(--color-surface-raised)]",
                            resolved === true && "bg-[var(--color-status-resolved)]",
                            resolved === false && "bg-[var(--color-status-failed)]",
                          )}
                        />
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  );
}

function PromptAbTable({ records }: { records: EvalRunRecord[] }) {
  const bySet = groupBy(records, (r) => r.prompt_set);
  const sets = Object.keys(bySet).sort();

  let pValue: number | null = null;
  if (sets.length >= 2) {
    const [a, b] = sets;
    const bySidA = new Map(bySet[a].map((r) => [r.scenario_id, r.resolved]));
    const bySidB = new Map(bySet[b].map((r) => [r.scenario_id, r.resolved]));
    const common = [...bySidA.keys()].filter((s) => bySidB.has(s));
    if (common.length > 0) {
      pValue = mcnemarExactFromPairs(
        common.map((s) => !!bySidB.get(s)),
        common.map((s) => !!bySidA.get(s)),
      );
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Prompt A/B</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Prompt set</TableHead>
              <TableHead>Resolved</TableHead>
              <TableHead>Diagnosis accuracy</TableHead>
              <TableHead>Malformed/call</TableHead>
              <TableHead>Tokens</TableHead>
              <TableHead>Wall (s)</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {sets.map((set) => {
              const rows = bySet[set];
              const n = rows.length;
              const resolved = rows.filter((r) => r.resolved).length;
              const diagOk = rows.filter((r) => r.diagnosis_correct).length;
              const totalLlmCalls = rows.reduce((s, r) => s + r.llm_calls, 0) || 1;
              const malformed = rows.reduce((s, r) => s + r.repairs, 0);
              const tokens = rows.reduce((s, r) => s + r.tokens_in + r.tokens_out, 0);
              const wall = rows.reduce((s, r) => s + r.wall_s, 0);
              return (
                <TableRow key={set}>
                  <TableCell className="font-mono-ids">{set}</TableCell>
                  <TableCell>
                    {resolved}/{n}
                  </TableCell>
                  <TableCell>{n ? `${((diagOk / n) * 100).toFixed(1)}%` : "-"}</TableCell>
                  <TableCell>{(malformed / totalLlmCalls).toFixed(3)}</TableCell>
                  <TableCell>{tokens}</TableCell>
                  <TableCell>{wall.toFixed(1)}</TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
        {pValue !== null && (
          <p className="text-xs text-[var(--color-fg-muted)]">
            McNemar exact p-value ({sets[1]} vs {sets[0]}): {pValue.toFixed(4)}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function AblationTable({ records }: { records: EvalRunRecord[] }) {
  const byCell = groupBy(records, (r) => r.cell);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Ablation</CardTitle>
      </CardHeader>
      <CardContent>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Disabled mechanism</TableHead>
              <TableHead>Resolved</TableHead>
              <TableHead>n</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {Object.entries(byCell)
              .sort(([a], [b]) => a.localeCompare(b))
              .map(([cell, rows]) => (
                <TableRow key={cell}>
                  <TableCell className="font-mono-ids">{cell}</TableCell>
                  <TableCell>{rows.filter((r) => r.resolved).length}</TableCell>
                  <TableCell>{rows.length}</TableCell>
                </TableRow>
              ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

export function EvalPage() {
  const { data: runSets } = useQuery({ queryKey: ["run-sets"], queryFn: api.listRunSets });
  const [selected, setSelected] = useState<string>("");

  const effectiveId = selected || runSets?.[0]?.run_set_id || "";
  const { data: detail, isLoading } = useQuery({
    queryKey: ["run-set", effectiveId],
    queryFn: () => api.getRunSet(effectiveId),
    enabled: !!effectiveId,
  });

  const byCell = useMemo(
    () => (detail ? groupBy(detail.records, (r) => r.cell) : {}),
    [detail],
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">Evaluation</h1>
        <Select className="w-80" value={effectiveId} onChange={(e) => setSelected(e.target.value)}>
          {(runSets ?? []).map((rs) => (
            <option key={rs.run_set_id} value={rs.run_set_id}>
              {rs.run_set_id} ({rs.kind}, {rs.llm_mode}, {rs.n_resolved}/{rs.n_runs})
            </option>
          ))}
        </Select>
      </div>

      {!runSets?.length && (
        <Card>
          <CardContent className="py-8 text-center text-sm text-[var(--color-fg-muted)]">
            No run sets yet — run <code className="font-mono-ids">roc eval matrix</code> first.
          </CardContent>
        </Card>
      )}
      {isLoading && <p className="text-sm text-[var(--color-fg-muted)]">Loading…</p>}

      {detail && detail.kind === "prompts" && <PromptAbTable records={detail.records} />}
      {detail && detail.kind === "ablation" && <AblationTable records={detail.records} />}

      {detail && (detail.kind === "matrix" || detail.kind === "safety") && (
        <>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            {Object.keys(byCell)
              .sort((a, b) => CELL_ORDER.indexOf(a) - CELL_ORDER.indexOf(b))
              .map((cell) => (
                <MatrixTile key={cell} cell={cell} rows={byCell[cell]} />
              ))}
          </div>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Uplift byCell={byCell} />
            <OutcomeBars byCell={byCell} />
          </div>
          <Heatmap records={detail.records} />
        </>
      )}

      {detail && (
        <Card>
          <CardHeader>
            <CardTitle>Summary</CardTitle>
          </CardHeader>
          <CardContent className="flex items-center gap-3 text-sm text-[var(--color-fg-muted)]">
            <Badge variant="neutral">{detail.llm_mode}</Badge>
            <span>{new Date(detail.created_at).toLocaleString()}</span>
            <span>
              {detail.n_resolved}/{detail.n_runs} resolved overall
            </span>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
