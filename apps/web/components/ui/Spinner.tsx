import { Loader2 } from "lucide-react";
import { cn } from "@/lib/cn";

export function Spinner({ className }: { className?: string }) {
  return <Loader2 aria-hidden="true" className={cn("h-4 w-4 animate-spin", className)} />;
}

/** Whole-page wait, for example while the session is being checked. */
export function FullPageLoading({ label = "Loading…" }: { label?: string }) {
  return (
    <div role="status" className="flex min-h-screen items-center justify-center gap-2 text-ink-secondary">
      <Spinner />
      <span>{label}</span>
    </div>
  );
}
