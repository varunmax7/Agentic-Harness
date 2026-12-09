import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md text-sm font-medium transition-colors disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--color-bg)]",
  {
    variants: {
      variant: {
        default: "bg-[var(--color-status-open)] text-white hover:opacity-90",
        secondary:
          "bg-[var(--color-surface-raised)] text-[var(--color-fg)] border border-[var(--color-border)] hover:bg-[var(--color-border)]",
        destructive: "bg-[var(--color-status-failed)] text-white hover:opacity-90",
        success: "bg-[var(--color-status-resolved)] text-black hover:opacity-90",
        outline:
          "border border-[var(--color-border)] text-[var(--color-fg)] hover:bg-[var(--color-surface-raised)]",
        ghost: "text-[var(--color-fg-muted)] hover:text-[var(--color-fg)] hover:bg-[var(--color-surface-raised)]",
      },
      size: {
        default: "h-9 px-4 py-2",
        sm: "h-8 px-3 text-xs",
        lg: "h-10 px-6",
        icon: "h-9 w-9",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export function Button({ className, variant, size, ...props }: ButtonProps) {
  return <button className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
