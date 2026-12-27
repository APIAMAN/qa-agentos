"use client";

import Link from "next/link";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { DataTable } from "@/components/reports/DataTable";
import { ApiContent } from "@/components/ui/ApiContent";
import { Card, CardHeader, PageHeader } from "@/components/ui/Card";
import { RefreshButton } from "@/components/ui/Data";
import { Alert } from "@/components/ui/Feedback";
import { formatDateTime, formatNumber } from "@/lib/format";
import type { Agent, Page, ResolvedModel, Run } from "@/lib/types";
import { useApi } from "@/lib/useApi";

interface UsedModel {
  key: string;
  model: ResolvedModel;
  runs: number;
  lastRun: Run;
}

/** Models chosen for the given runs, newest use first. A run counts once per model. */
function modelsUsed(runs: Run[]): UsedModel[] {
  const used = new Map<string, UsedModel>();
  for (const run of runs) {
    const models = new Map(Object.values(run.resolved_models).map((m) => [`${m.provider}/${m.name ?? m.gateway_model_key}`, m]));
    for (const [key, model] of models) {
      const entry = used.get(key);
      if (entry) entry.runs += 1;
      else used.set(key, { key, model, runs: 1, lastRun: run });
    }
  }
  return [...used.values()];
}

export default function ModelsPage() {
  const runs = useApi<Page<Run>>("/v1/runs?limit=100");
  const agents = useApi<Agent[]>("/v1/agents");

  return (
    <ConsoleShell>
      <PageHeader
        title="Models"
        description="Which models your runs used, and what each agent needs."
        actions={
          <RefreshButton
            onClick={() => {
              void runs.reload();
              void agents.reload();
            }}
            loading={runs.loading || agents.loading}
          />
        }
      />
      <Alert>
        This page is read-only. The API does not offer the model catalog, prices or provider settings yet. An administrator sets them in <span className="font-mono text-sm">models.yaml</span> and the model gateway.
      </Alert>
      <Card>
        <CardHeader
          title="Models used"
          description={runs.data ? (runs.data.total > runs.data.items.length ? `From the newest ${formatNumber(runs.data.items.length)} of ${formatNumber(runs.data.total)} runs in this project` : "From all runs in this project") : undefined}
        />
        <ApiContent state={runs} errorTitle="Runs could not be loaded" rows={3}>
          {({ items }) => (
            <DataTable
              label="Models used"
              rows={modelsUsed(items)}
              empty="No run has used a model yet."
              columns={[
                { header: "Model", cell: (m) => <span className="font-medium">{m.model.name ?? m.model.gateway_model_key}</span> },
                { header: "Provider", cell: (m) => m.model.provider },
                { header: "Capabilities", cell: (m) => m.model.capabilities?.join(", ") },
                { header: "Context window", cell: (m) => formatNumber(m.model.context_window), numeric: true },
                { header: "Runs", cell: (m) => formatNumber(m.runs), numeric: true },
                {
                  header: "Last chosen",
                  cell: (m) => (
                    <Link href={`/runs/${m.lastRun.id}`} className="text-accent-hover hover:underline">
                      {formatDateTime(m.lastRun.created_at)}
                    </Link>
                  ),
                },
              ]}
            />
          )}
        </ApiContent>
      </Card>
      <Card>
        <CardHeader title="What agents need" description="A run starts only when an available model meets these needs." />
        <ApiContent state={agents} errorTitle="Agents could not be loaded" rows={3}>
          {(list) => (
            <DataTable
              label="What agents need"
              rows={list.flatMap((agent) => Object.entries(agent.model_requirements ?? {}).map(([slot, needs]) => ({ agent, slot, needs })))}
              empty="No active agent has model requirements."
              columns={[
                {
                  header: "Agent",
                  cell: ({ agent }) => (
                    <Link href={`/agents/${agent.slug}`} className="font-medium text-accent-hover hover:underline">
                      {agent.name}
                    </Link>
                  ),
                },
                { header: "Purpose", cell: ({ slot }) => slot },
                { header: "Capabilities", cell: ({ needs }) => needs.capabilities?.join(", ") },
                { header: "Smallest context", cell: ({ needs }) => formatNumber(needs.min_context_window), numeric: true },
                { header: "Structured output", cell: ({ needs }) => (needs.structured_output ? "Required" : "Not required") },
              ]}
            />
          )}
        </ApiContent>
      </Card>
    </ConsoleShell>
  );
}
