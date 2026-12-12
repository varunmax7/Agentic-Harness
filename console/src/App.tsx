import { NavLink, Route, Routes } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, ClipboardCheck, FlaskConical, Radio, ShieldAlert } from "lucide-react";
import { api } from "@/api/client";
import { AuthGate, SignedInAs } from "@/components/AuthGate";
import { cn } from "@/lib/utils";
import { IncidentsPage } from "@/pages/IncidentsPage";
import { IncidentDetailPage } from "@/pages/IncidentDetailPage";
import { ApprovalsPage } from "@/pages/ApprovalsPage";
import { ChaosPage } from "@/pages/ChaosPage";
import { EvalPage } from "@/pages/EvalPage";

const NAV_ITEMS = [
  { to: "/", label: "Incidents", icon: Radio, end: true },
  { to: "/approvals", label: "Approvals", icon: ClipboardCheck },
  { to: "/chaos", label: "Chaos", icon: ShieldAlert },
  { to: "/eval", label: "Evaluation", icon: FlaskConical },
];

function HaltBanner() {
  const { data } = useQuery({
    queryKey: ["halt"],
    queryFn: api.getHalt,
    refetchInterval: 5000,
  });
  if (!data?.on) return null;
  return (
    <div className="flex items-center gap-2 border-b border-[var(--color-status-failed)]/40 bg-[var(--color-status-failed)]/10 px-4 py-2 text-sm text-[var(--color-status-failed)]">
      <AlertTriangle className="h-4 w-4 shrink-0" />
      <span className="font-medium">HALT is on</span>
      {data.reason && <span className="text-[var(--color-fg-muted)]">— {data.reason}</span>}
    </div>
  );
}

export default function App() {
  return (
    <AuthGate>
      <Shell />
    </AuthGate>
  );
}

function Shell() {
  return (
    <div className="flex min-h-screen">
      <aside className="flex w-56 shrink-0 flex-col border-r border-[var(--color-border)] bg-[var(--color-surface)] p-4">
        <div className="mb-6 px-1">
          <div className="text-sm font-semibold text-[var(--color-fg)]">ROC Ops Console</div>
          <div className="text-xs text-[var(--color-fg-muted)]">Resilient Ops Copilot</div>
        </div>
        <nav className="flex flex-col gap-1">
          {NAV_ITEMS.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                cn(
                  "flex items-center gap-2 rounded-md px-3 py-2 text-sm transition-colors",
                  isActive
                    ? "bg-[var(--color-status-open)] text-white"
                    : "text-[var(--color-fg-muted)] hover:bg-[var(--color-surface-raised)] hover:text-[var(--color-fg)]",
                )
              }
            >
              <Icon className="h-4 w-4" />
              {label}
            </NavLink>
          ))}
        </nav>
        <SignedInAs />
      </aside>
      <div className="flex min-h-screen flex-1 flex-col">
        <HaltBanner />
        <main className="flex-1 p-6">
          <Routes>
            <Route path="/" element={<IncidentsPage />} />
            <Route path="/incidents/:threadId" element={<IncidentDetailPage />} />
            <Route path="/approvals" element={<ApprovalsPage />} />
            <Route path="/chaos" element={<ChaosPage />} />
            <Route path="/eval" element={<EvalPage />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
