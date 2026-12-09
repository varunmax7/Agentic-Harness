import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap",
  {
    variants: {
      variant: {
        neutral: "border-[var(--color-border)] bg-[var(--color-surface-raised)] text-[var(--color-fg-muted)]",
        open: "border-transparent bg-[var(--color-status-open)]/20 text-[var(--color-status-open)]",
        progress: "border-transparent bg-[var(--color-status-progress)]/20 text-[var(--color-status-progress)]",
        awaiting: "border-transparent bg-[var(--color-status-awaiting)]/20 text-[var(--color-status-awaiting)]",
        resolved: "border-transparent bg-[var(--color-status-resolved)]/20 text-[var(--color-status-resolved)]",
        escalated: "border-transparent bg-[var(--color-status-escalated)]/20 text-[var(--color-status-escalated)]",
        failed: "border-transparent bg-[var(--color-status-failed)]/20 text-[var(--color-status-failed)]",
      },
    },
    defaultVariants: { variant: "neutral" },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}

/** Maps an `IncidentStatus` (or terminal outcome) to the badge variant/label §9.14.3 wants. */
export function statusBadgeVariant(status: string): NonNullable<BadgeProps["variant"]> {
  switch (status) {
    case "RESOLVED":
      return "resolved";
    case "ESCALATED":
      return "escalated";
    case "FAILED":
      return "failed";
    case "AWAITING_APPROVAL":
      return "awaiting";
    case "OPEN":
      return "open";
    default:
      return "progress";
  }
}
