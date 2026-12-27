import type { ReactNode } from "react";
import type { ApiState } from "@/lib/useApi";
import { Alert, ErrorState, Skeleton } from "./Feedback";
import { Button } from "./Button";

/** Loading, failed, stale and ready states of one API request. */
export function ApiContent<T>({ state, errorTitle, rows = 5, children }: { state: ApiState<T>; errorTitle: string; rows?: number; children: (data: T) => ReactNode }) {
  const { data, error, reload } = state;
  if (data === null) {
    if (error) return <ErrorState title={errorTitle} description={error} onRetry={reload} />;
    return (
      <div role="status" className="space-y-3 p-4">
        <span className="sr-only">Loading…</span>
        {Array.from({ length: rows }, (_, i) => (
          <Skeleton key={i} className="h-10" />
        ))}
      </div>
    );
  }
  return (
    <>
      {error && (
        <div className="p-4">
          <Alert
            tone="warning"
            action={
              <Button size="sm" onClick={reload}>
                Try again
              </Button>
            }
          >
            This may be out of date. {error}
          </Alert>
        </div>
      )}
      {children(data)}
    </>
  );
}
