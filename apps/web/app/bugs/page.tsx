"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Bug } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { Badge, SeverityBadge } from "@/components/ui/Badge";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { FilterGroup, RefreshButton, SearchInput } from "@/components/ui/Data";
import { Alert, EmptyState, ErrorState, Skeleton } from "@/components/ui/Feedback";
import { Table, Td, Th } from "@/components/ui/Table";
import { errorMessage, readJson } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/format";
import type { Page, Run } from "@/lib/types";

const BATCH = 100;
const LAUNCH = "/runs/new?agent=bug-analyzer";
const SEVERITIES = [
  { value: "", label: "All" },
  { value: "critical", label: "Critical" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
];

/** The API lists runs, not bugs, so this reads finished runs in batches and keeps the Bug Analyzer's. */
function useBugRuns() {
  const { apiFetch } = useAuth();
  const [runs, setRuns] = useState<Run[]>([]);
  const [checked, setChecked] = useState(0);
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadBatch = useCallback(
    async (offset: number, isCurrent: () => boolean = () => true) => {
      setLoading(true);
      setError(null);
      try {
        const page = await readJson<Page<Run>>(await apiFetch(`/v1/runs?status=succeeded&limit=${BATCH}&offset=${offset}`));
        if (!isCurrent()) return;
        const found = page.items.filter((r) => r.resolved_agent?.slug === "bug-analyzer" && r.output_payload);
        // New runs shift the pages, so a batch can repeat runs that are already listed.
        setRuns((prev) => (offset === 0 ? found : [...prev, ...found.filter((r) => !prev.some((p) => p.id === r.id))]));
        setChecked(Math.min(offset + page.items.length, page.total));
        setTotal(page.total);
      } catch (err) {
        if (isCurrent()) setError(errorMessage(err));
      } finally {
        if (isCurrent()) setLoading(false);
      }
    },
    [apiFetch]
  );

  useEffect(() => {
    let current = true;
    setRuns([]);
    setTotal(null);
    void loadBatch(0, () => current);
    return () => {
      current = false;
    };
  }, [loadBatch]);

  return { runs, checked, total, loading, error, reload: () => loadBatch(0), loadMore: () => loadBatch(checked) };
}

const field = (run: Run, key: string) => (typeof run.output_payload?.[key] === "string" ? (run.output_payload[key] as string) : "");

export default function BugsPage() {
  const { runs, checked, total, loading, error, reload, loadMore } = useBugRuns();
  const [severity, setSeverity] = useState("");
  const [search, setSearch] = useState("");

  const visible = useMemo(() => {
    const term = search.trim().toLowerCase();
    return runs.filter((r) => (!severity || field(r, "severity") === severity) && [field(r, "title"), field(r, "category"), field(r, "affected_component"), r.id].some((text) => text.toLowerCase().includes(term)));
  }, [runs, severity, search]);
  const more = total !== null && checked < total;

  return (
    <ConsoleShell>
      <PageHeader
        title="Bugs"
        description="Bug reports written by the Bug Analyzer, newest first."
        actions={
          <>
            <RefreshButton onClick={reload} loading={loading} />
            <ButtonLink href={LAUNCH} variant="primary">
              <Bug aria-hidden="true" className="h-4 w-4" />
              Analyze a log
            </ButtonLink>
          </>
        }
      />
      <Card>
        <div className="flex flex-col gap-3 border-b border-line p-3 lg:flex-row lg:items-center lg:justify-between">
          <FilterGroup label="Severity" options={SEVERITIES} value={severity} onChange={setSeverity} />
          <SearchInput label="Search loaded bugs" value={search} onChange={setSearch} />
        </div>
        {error && total !== null && (
          <div className="p-4">
            <Alert tone="danger">Bugs could not be updated. {error}</Alert>
          </div>
        )}
        {total === null ? (
          error ? (
            <ErrorState title="Bugs could not be loaded" description={error} onRetry={reload} />
          ) : (
            <div role="status" className="space-y-3 p-4">
              <span className="sr-only">Loading…</span>
              <Skeleton className="h-10" />
              <Skeleton className="h-10" />
              <Skeleton className="h-10" />
            </div>
          )
        ) : visible.length === 0 ? (
          <EmptyState
            icon={<Bug className="h-8 w-8" />}
            title={runs.length > 0 ? "No bug matches these filters" : "No bug reports found"}
            description={runs.length > 0 ? "Change the severity or the search text." : more ? "None of the runs checked so far came from the Bug Analyzer." : "Analyze a log to create the first report."}
            action={runs.length === 0 && !more && <ButtonLink href={LAUNCH}>Analyze a log</ButtonLink>}
          />
        ) : (
          <Table label="Bug reports">
            <thead>
              <tr>
                <Th>Bug</Th>
                <Th>Severity</Th>
                <Th className="hidden md:table-cell">Category</Th>
                <Th className="hidden lg:table-cell">Reported</Th>
              </tr>
            </thead>
            <tbody>
              {visible.map((run) => (
                <tr key={run.id} className="hover:bg-canvas">
                  <Td className="w-full min-w-40">
                    <Link href={`/runs/${run.id}/report`} className="break-words font-medium hover:text-accent-hover hover:underline">
                      {field(run, "title") || "Untitled bug"}
                    </Link>
                    {field(run, "affected_component") && <p className="break-words text-sm text-ink-secondary">{field(run, "affected_component")}</p>}
                  </Td>
                  <Td>{field(run, "severity") ? <SeverityBadge severity={field(run, "severity")} /> : "—"}</Td>
                  <Td className="hidden md:table-cell">{field(run, "category") ? <Badge>{field(run, "category").replace(/_/g, " ")}</Badge> : "—"}</Td>
                  <Td className="hidden whitespace-nowrap text-ink-secondary lg:table-cell">{formatDateTime(run.finished_at ?? run.created_at)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {total !== null && total > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm text-ink-secondary">
            <p>
              {formatNumber(runs.length)} bug {runs.length === 1 ? "report" : "reports"} in the newest {formatNumber(checked)} of {formatNumber(total)} successful runs. The API has no bug list yet.
            </p>
            {more && (
              <Button size="sm" loading={loading} onClick={loadMore}>
                Check older runs
              </Button>
            )}
          </div>
        )}
      </Card>
    </ConsoleShell>
  );
}
