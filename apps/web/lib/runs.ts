import type { Run } from "./types";

export const TERMINAL_STATUSES: readonly string[] = ["succeeded", "failed", "cancelled"];
export const ACTIVE_STATUSES: readonly string[] = ["queued", "preparing", "running", "waiting_for_approval"];

export function isTerminal(status: string): boolean {
  return TERMINAL_STATUSES.includes(status);
}

/** One line that tells runs of the same agent apart. */
export function describeInput(input: Record<string, unknown>): string {
  for (const key of ["requirements", "context", "instructions"]) {
    const value = input[key];
    if (typeof value === "string" && value.trim()) return value;
  }
  if (typeof input.log_artifact_id === "string") return `Log ${input.log_artifact_id.slice(0, 8)}`;
  if (typeof input.suite_id === "string") return `Saved suite ${input.suite_id.slice(0, 8)}`;
  if (typeof input.api_spec_id === "string") return `API description ${input.api_spec_id.slice(0, 8)}`;
  return JSON.stringify(input);
}

export function agentLabel(run: Run): string {
  return run.resolved_agent?.slug ?? "Unknown agent";
}
