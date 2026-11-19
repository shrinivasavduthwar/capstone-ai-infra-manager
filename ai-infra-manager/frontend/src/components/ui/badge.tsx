import { cva, type VariantProps } from "class-variance-authority";
import * as React from "react";
import { cn } from "@/lib/utils";

const badgeVariants = cva("inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium leading-none", {
  variants: {
    tone: {
      neutral: "bg-[var(--panel-2)] text-[var(--muted)]",
      good: "bg-[color-mix(in_oklab,var(--good)_18%,transparent)] text-[var(--good)]",
      warn: "bg-[color-mix(in_oklab,var(--warn)_18%,transparent)] text-[var(--warn)]",
      bad: "bg-[color-mix(in_oklab,var(--bad)_18%,transparent)] text-[var(--bad)]",
      accent: "bg-[color-mix(in_oklab,var(--accent)_18%,transparent)] text-[var(--accent)]",
    },
  },
  defaultVariants: { tone: "neutral" },
});

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}

export const Badge = ({ className, tone, ...p }: BadgeProps) => <span className={cn(badgeVariants({ tone }), className)} {...p} />;

export function statusTone(s: string | undefined | null): BadgeProps["tone"] {
  if (!s) return "neutral";
  if (["success", "normal", "ok", "verified"].includes(s)) return "good";
  if (["warning", "recommended", "pending", "refused", "rejected", "cooldown"].includes(s)) return "warn";
  if (["critical", "failed", "rolled_back", "error"].includes(s)) return "bad";
  return "neutral";
}
