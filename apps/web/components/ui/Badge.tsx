import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info" | "orange" | "critical";

const TONE: Record<Tone, string> = {
  neutral: "border-line bg-subtle text-ink-secondary",
  accent: "border-accent-line bg-accent-soft text-accent-hover",
  success: "border-success-line bg-success-soft text-success",
  warning: "border-warning-line bg-warning-soft text-warning",
  danger: "border-danger-line bg-danger-soft text-danger",
  info: "border-info-line bg-info-soft text-info",
  orange: "border-orange-line bg-orange-soft text-orange",
  critical: "border-danger bg-danger text-white",
};

export function Badge({ tone = "neutral", className, children }: { tone?: Tone; className?: string; children: ReactNode }) {
  return (
    <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium", TONE[tone], className)}>
      {children}
    </span>
  );
}

const STATUS: Record<string, { label: string; tone: Tone }> = {
  queued: { label: "Queued", tone: "neutral" },
  preparing: { label: "Preparing", tone: "info" },
  running: { label: "Running", tone: "info" },
  waiting_for_approval: { label: "Waiting for approval", tone: "warning" },
  succeeded: { label: "Succeeded", tone: "success" },
  completed: { label: "Completed", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  pending: { label: "Pending", tone: "warning" },
  approved: { label: "Approved", tone: "success" },
  rejected: { label: "Rejected", tone: "danger" },
  passed: { label: "Passed", tone: "success" },
  passed_with_repair: { label: "Passed with repair", tone: "warning" },
  error: { label: "Error", tone: "orange" },
  skipped: { label: "Skipped", tone: "neutral" },
  timed_out: { label: "Timed out", tone: "danger" },
  interrupted: { label: "Interrupted", tone: "warning" },
  inconclusive: { label: "Inconclusive", tone: "warning" },
};

/** Run, step and approval statuses, and test verdicts. An unknown status is shown as the API sent it. */
export function StatusBadge({ status }: { status: string }) {
  const known = STATUS[status];
  return <Badge tone={known?.tone}>{known?.label ?? status}</Badge>;
}

const SEVERITY: Record<string, { label: string; tone: Tone }> = {
  critical: { label: "Critical", tone: "critical" },
  high: { label: "High", tone: "orange" },
  medium: { label: "Medium", tone: "warning" },
  low: { label: "Low", tone: "neutral" },
};

export function SeverityBadge({ severity }: { severity: string }) {
  const known = SEVERITY[severity];
  return <Badge tone={known?.tone}>{known?.label ?? severity}</Badge>;
}
