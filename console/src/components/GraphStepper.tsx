import { STEPPER_ORDER } from "@/api/types";
import { cn } from "@/lib/utils";

const TERMINAL_STYLE: Record<string, string> = {
  RESOLVED: "bg-[var(--color-status-resolved)] text-black",
  ESCALATED: "bg-[var(--color-status-escalated)] text-black",
  FAILED: "bg-[var(--color-status-failed)] text-white",
};

/** The incident status-machine stepper (§9.14.3: "graph stepper, node states"). */
export function GraphStepper({ status }: { status: string }) {
  const terminal = status in TERMINAL_STYLE;
  const currentIndex = STEPPER_ORDER.indexOf(status as never);

  return (
    <div className="flex items-center gap-1 overflow-x-auto py-1">
      {STEPPER_ORDER.map((step, i) => {
        const done = !terminal && currentIndex > i;
        const active = !terminal && currentIndex === i;
        return (
          <div key={step} className="flex items-center gap-1">
            <div
              className={cn(
                "whitespace-nowrap rounded-full px-3 py-1 text-xs font-medium",
                done && "bg-[var(--color-status-resolved)]/20 text-[var(--color-status-resolved)]",
                active && "bg-[var(--color-status-open)] text-white",
                !done && !active && "bg-[var(--color-surface-raised)] text-[var(--color-fg-muted)]",
              )}
            >
              {step}
            </div>
            {i < STEPPER_ORDER.length - 1 && (
              <div className="h-px w-3 bg-[var(--color-border)]" />
            )}
          </div>
        );
      })}
      {terminal && (
        <>
          <div className="h-px w-3 bg-[var(--color-border)]" />
          <div
            className={cn(
              "whitespace-nowrap rounded-full px-3 py-1 text-xs font-semibold",
              TERMINAL_STYLE[status],
            )}
          >
            {status}
          </div>
        </>
      )}
    </div>
  );
}
