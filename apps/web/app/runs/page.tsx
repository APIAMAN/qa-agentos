"use client";

import { Suspense, useMemo, useState } from "react";
import { Activity, Play } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { RunsTable } from "@/components/runs/RunsTable";
import { ApiContent } from "@/components/ui/ApiContent";
import { ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { FilterGroup, Pagination, RefreshButton, SearchInput } from "@/components/ui/Data";
import { EmptyState } from "@/components/ui/Feedback";
import { agentLabel, describeInput, isTerminal } from "@/lib/runs";
import type { Page, Run } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useQueryState } from "@/lib/useQueryState";

const PAGE_SIZE = 20;
const STATUSES = [
  { value: "", label: "All" },
  { value: "queued", label: "Queued" },
  { value: "preparing", label: "Preparing" },
  { value: "running", label: "Running" },
  { value: "waiting_for_approval", label: "Waiting for approval" },
  { value: "succeeded", label: "Succeeded" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

function RunsView() {
  const { params, update, page, setPage } = useQueryState();
  const status = params.get("status") ?? "";
  const [search, setSearch] = useState("");
  const [hasActive, setHasActive] = useState(true);

  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (status) query.set("status", status);
  const runs = useApi<Page<Run>>(`/v1/runs?${query}`, hasActive ? 5000 : undefined);

  // Keep refreshing only while something on this page can still change.
  const active = runs.data ? runs.data.items.some((r) => !isTerminal(r.status)) : false;
  if (runs.data && active !== hasActive) setHasActive(active);

  const term = search.trim().toLowerCase();
  const visible = useMemo(
    () => (runs.data?.items ?? []).filter((r) => [r.id, agentLabel(r), describeInput(r.input_payload), r.error_message ?? ""].some((text) => text.toLowerCase().includes(term))),
    [runs.data, term]
  );

  return (
    <>
      <PageHeader
        title="Runs"
        description="Every agent run in this project, newest first."
        actions={
          <>
            <RefreshButton onClick={runs.reload} loading={runs.loading} />
            <ButtonLink href="/runs/new" variant="primary">
              <Play aria-hidden="true" className="h-4 w-4" />
              New run
            </ButtonLink>
          </>
        }
      />
      <Card>
        <div className="flex flex-col gap-3 border-b border-line p-3 xl:flex-row xl:items-center xl:justify-between">
          <FilterGroup label="Status" options={STATUSES} value={status} onChange={(value) => update({ status: value || null, page: null })} />
          <SearchInput label="Search this page" value={search} onChange={setSearch} />
        </div>
        <ApiContent state={runs} errorTitle="Runs could not be loaded">
          {({ items, total }) => (
            <>
              {visible.length > 0 ? (
                <RunsTable runs={visible} />
              ) : term && items.length > 0 ? (
                <EmptyState
                  title="No match on this page"
                  description="Search looks through the runs on this page only, because the API has no run search."
                  action={UUID.test(term) && <ButtonLink href={`/runs/${term}`}>Open run {term.slice(0, 8)}</ButtonLink>}
                />
              ) : (
                <EmptyState
                  icon={<Activity className="h-8 w-8" />}
                  title={status ? "No runs with this status" : "No runs yet"}
                  description={status ? "Choose another status to see more runs." : "Start a run to see it here."}
                  action={!status && <ButtonLink href="/runs/new" variant="primary">New run</ButtonLink>}
                />
              )}
              {total > 0 && <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />}
            </>
          )}
        </ApiContent>
      </Card>
    </>
  );
}

export default function RunsPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <RunsView />
      </Suspense>
    </ConsoleShell>
  );
}
