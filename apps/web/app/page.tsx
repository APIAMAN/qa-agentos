"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Activity, CheckSquare, Play } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { RunsTable } from "@/components/runs/RunsTable";
import { ApiContent } from "@/components/ui/ApiContent";
import { ButtonLink } from "@/components/ui/Button";
import { Card, CardHeader, PageHeader } from "@/components/ui/Card";
import { RefreshButton, Stat } from "@/components/ui/Data";
import { Alert, EmptyState, ErrorState, Skeleton } from "@/components/ui/Feedback";
import { errorMessage, readJson } from "@/lib/api";
import { formatCost, formatDateTime, formatNumber } from "@/lib/format";
import { ACTIVE_STATUSES } from "@/lib/runs";
import type { Approval, Page, Run } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const STATUSES = [
  { value: "queued", label: "Queued" },
  { value: "preparing", label: "Preparing" },
  { value: "running", label: "Running" },
  { value: "waiting_for_approval", label: "Waiting for approval" },
  { value: "succeeded", label: "Succeeded" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];
const RECENT = 100; // the most runs the API returns at once

type Counts = Record<string, number>;

/** Exact counts for the whole project: every list answer carries the total for its filter. */
function useRunCounts() {
  const { apiFetch } = useAuth();
  const [counts, setCounts] = useState<Counts | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    async (isCurrent: () => boolean = () => true) => {
      try {
        const entries = await Promise.all(
          STATUSES.map(async ({ value }) => [value, (await readJson<Page<Run>>(await apiFetch(`/v1/runs?status=${value}&limit=1`))).total] as const)
        );
        if (!isCurrent()) return;
        setCounts(Object.fromEntries(entries));
        setError(null);
      } catch (err) {
        if (isCurrent()) setError(errorMessage(err));
      }
    },
    [apiFetch]
  );

  useEffect(() => {
    let current = true;
    setCounts(null);
    void load(() => current);
    return () => {
      current = false;
    };
  }, [load]);

  return { counts, error, reload: () => load() };
}

/** One colour, because only the lengths are compared; every bar carries its label and number. */
function StatusBars({ counts }: { counts: Counts }) {
  const max = Math.max(1, ...Object.values(counts));
  return (
    <ul className="space-y-1 p-3">
      {STATUSES.map(({ value, label }) => (
        <li key={value}>
          <Link href={`/runs?status=${value}`} className="grid grid-cols-[9.5rem_1fr_3.5rem] items-center gap-3 rounded-md px-1 py-1.5 hover:bg-subtle">
            <span className="text-sm">{label}</span>
            <span aria-hidden="true" className="h-2">
              {counts[value] > 0 && <span className="block h-2 rounded-r bg-accent" style={{ width: `max(${(counts[value] / max) * 100}%, 4px)` }} />}
            </span>
            <span className="text-right text-sm tabular-nums">{formatNumber(counts[value])}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

export default function DashboardPage() {
  const { selectedProject } = useAuth();
  const counts = useRunCounts();
  const recent = useApi<Page<Run>>(`/v1/runs?limit=${RECENT}`);
  const approvals = useApi<Page<Approval>>("/v1/approvals?status=pending&limit=5");

  const sum = (statuses: readonly string[]) => (counts.counts ? statuses.reduce((n, s) => n + (counts.counts?.[s] ?? 0), 0) : null);
  const finished = sum(["succeeded", "failed"]);
  const succeeded = sum(["succeeded"]);
  const recentRuns = recent.data?.items ?? [];
  const recentLabel = recent.data ? (recent.data.total > recentRuns.length ? `Newest ${formatNumber(recentRuns.length)} runs` : "All runs") : undefined;
  const value = (n: number | null, failed: string | null) => (n !== null ? formatNumber(n) : failed ? "—" : <Skeleton className="h-7 w-16" />);

  const reload = () => {
    void counts.reload();
    void recent.reload();
    void approvals.reload();
  };

  return (
    <ConsoleShell>
      <PageHeader
        title="Dashboard"
        description={selectedProject ? `Activity in ${selectedProject.name}` : undefined}
        actions={
          <>
            <RefreshButton onClick={reload} loading={recent.loading} />
            <ButtonLink href="/runs/new" variant="primary">
              <Play aria-hidden="true" className="h-4 w-4" />
              New run
            </ButtonLink>
          </>
        }
      />

      {counts.error && counts.counts && <Alert tone="warning">The run counts may be out of date. {counts.error}</Alert>}

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Stat label="Total runs" value={value(sum(STATUSES.map((s) => s.value)), counts.error)} />
        <Stat label="In progress" value={value(sum(ACTIVE_STATUSES), counts.error)} />
        <Stat
          label="Success rate"
          value={finished === null ? value(null, counts.error) : finished === 0 ? "—" : `${Math.round(((succeeded ?? 0) / finished) * 100)}%`}
          hint={finished === null ? undefined : finished === 0 ? "No finished runs yet" : `${formatNumber(succeeded)} of ${formatNumber(finished)} finished runs`}
        />
        <Stat label="Tokens" value={value(recent.data && recentRuns.reduce((n, r) => n + r.tokens_input + r.tokens_output, 0), recent.error)} hint={recentLabel} />
        <Stat label="Cost" value={recent.data ? formatCost(recentRuns.reduce((n, r) => n + r.cost_usd, 0)) : value(null, recent.error)} hint={recentLabel} />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader title="Runs by status" />
          {counts.counts ? (
            <StatusBars counts={counts.counts} />
          ) : counts.error ? (
            <ErrorState title="Counts could not be loaded" description={counts.error} onRetry={counts.reload} />
          ) : (
            <div className="p-4">
              <Skeleton className="h-52" />
            </div>
          )}
        </Card>

        <Card>
          <CardHeader
            title="Waiting for you"
            description={approvals.data && approvals.data.total > 0 ? `${formatNumber(approvals.data.total)} pending ${approvals.data.total === 1 ? "approval" : "approvals"}` : undefined}
            actions={
              <ButtonLink size="sm" href="/approvals">
                View approvals
              </ButtonLink>
            }
          />
          <ApiContent state={approvals} errorTitle="Approvals could not be loaded" rows={3}>
            {({ items }) =>
              items.length === 0 ? (
                <EmptyState icon={<CheckSquare className="h-8 w-8" />} title="Nothing to approve" description="Runs that need a decision appear here." />
              ) : (
                <ul className="divide-y divide-line">
                  {items.map((a) => (
                    <li key={a.id} className="px-4 py-3">
                      <Link href={`/runs/${a.run_id}`} className="line-clamp-2 break-words font-medium hover:text-accent-hover hover:underline">
                        {a.prompt_text}
                      </Link>
                      <p className="break-words text-sm text-ink-secondary">
                        {a.action_type}, requested {formatDateTime(a.created_at)}
                      </p>
                    </li>
                  ))}
                </ul>
              )
            }
          </ApiContent>
        </Card>
      </div>

      <Card>
        <CardHeader
          title="Recent runs"
          actions={
            <ButtonLink size="sm" href="/runs">
              View all runs
            </ButtonLink>
          }
        />
        <ApiContent state={recent} errorTitle="Runs could not be loaded">
          {({ items }) =>
            items.length === 0 ? (
              <EmptyState
                icon={<Activity className="h-8 w-8" />}
                title="No runs yet"
                description="Start a run to see activity here."
                action={
                  <ButtonLink href="/runs/new" variant="primary">
                    New run
                  </ButtonLink>
                }
              />
            ) : (
              <RunsTable runs={items.slice(0, 8)} label="Recent runs" />
            )
          }
        </ApiContent>
      </Card>
    </ConsoleShell>
  );
}
