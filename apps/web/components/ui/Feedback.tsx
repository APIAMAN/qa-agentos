import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import { cn } from "@/lib/cn";
import { Button } from "./Button";

const ALERT = {
  info: { icon: Info, className: "border-info-line bg-info-soft", iconClass: "text-info" },
  success: { icon: CheckCircle2, className: "border-success-line bg-success-soft", iconClass: "text-success" },
  warning: { icon: AlertTriangle, className: "border-warning-line bg-warning-soft", iconClass: "text-warning" },
  danger: { icon: XCircle, className: "border-danger-line bg-danger-soft", iconClass: "text-danger" },
};

/** Inline message. Problems are announced at once, other tones when the screen reader is idle. */
export function Alert({ tone = "info", action, children }: { tone?: keyof typeof ALERT; action?: ReactNode; children: ReactNode }) {
  const { icon: Icon, className, iconClass } = ALERT[tone];
  return (
    <div role={tone === "danger" ? "alert" : "status"} className={cn("flex items-start gap-3 rounded-lg border px-4 py-3", className)}>
      <Icon aria-hidden="true" className={cn("mt-0.5 h-4 w-4 shrink-0", iconClass)} />
      <div className="min-w-0 flex-1 text-ink">{children}</div>
      {action}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden="true" className={cn("animate-pulse rounded-md bg-line", className)} />;
}

interface StateProps {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  /** Use "h1" when this is the whole page. */
  heading?: "h1" | "h2" | "h3";
}

function State({ icon, title, description, action, heading: Heading = "h2" }: StateProps & { icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center px-6 py-12 text-center">
      {icon && (
        <div aria-hidden="true" className="mb-4 text-ink-muted">
          {icon}
        </div>
      )}
      <Heading className="text-lg font-semibold text-ink">{title}</Heading>
      {description && <p className="mt-1 max-w-md text-ink-secondary">{description}</p>}
      {action && <div className="mt-6 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  );
}

/** Nothing to show. Say why, and offer the next step. */
export function EmptyState(props: StateProps & { icon?: ReactNode }) {
  return <State {...props} />;
}

export function ErrorState({ title = "Something went wrong", description, onRetry, action, heading }: Partial<StateProps> & { onRetry?: () => void }) {
  return (
    <div role="alert">
      <State
        icon={<AlertTriangle className="h-8 w-8 text-danger" />}
        title={title}
        description={description}
        heading={heading}
        action={
          (onRetry || action) && (
            <>
              {onRetry && (
                <Button variant="primary" onClick={onRetry}>
                  Try again
                </Button>
              )}
              {action}
            </>
          )
        }
      />
    </div>
  );
}
