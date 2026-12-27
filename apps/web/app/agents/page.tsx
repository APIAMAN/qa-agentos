"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { Bot, Play } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge } from "@/components/ui/Badge";
import { ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { FilterGroup, RefreshButton, SearchInput } from "@/components/ui/Data";
import { EmptyState } from "@/components/ui/Feedback";
import type { Agent } from "@/lib/types";
import { useApi } from "@/lib/useApi";

export default function AgentsPage() {
  const agents = useApi<Agent[]>("/v1/agents?include_inactive=true");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");

  const visible = useMemo(() => {
    const term = search.trim().toLowerCase();
    return (agents.data ?? []).filter(
      (a) => (!filter || a.is_active === (filter === "active")) && [a.name, a.slug, a.description ?? ""].some((text) => text.toLowerCase().includes(term))
    );
  }, [agents.data, search, filter]);

  return (
    <ConsoleShell>
      <PageHeader title="Agents" description="The agents you can run, with their inputs and versions." actions={<RefreshButton onClick={agents.reload} loading={agents.loading} />} />
      <Card className="flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between">
        <FilterGroup
          label="Status"
          options={[
            { value: "", label: "All" },
            { value: "active", label: "Active" },
            { value: "inactive", label: "Inactive" },
          ]}
          value={filter}
          onChange={setFilter}
        />
        <SearchInput label="Search agents" value={search} onChange={setSearch} />
      </Card>
      <ApiContent state={agents} errorTitle="Agents could not be loaded" rows={3}>
        {(all) =>
          visible.length === 0 ? (
            <Card>
              <EmptyState
                icon={<Bot className="h-8 w-8" />}
                title={all.length === 0 ? "No agents" : "No agent matches"}
                description={all.length === 0 ? "The API returned no agents. They are loaded from the agents folder when the platform is set up." : "Change the filter or the search text."}
              />
            </Card>
          ) : (
            <ul className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {visible.map((agent) => (
                <li key={agent.id}>
                  <Card className="flex h-full flex-col gap-3 p-4">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <h2 className="text-lg font-semibold">
                          <Link href={`/agents/${agent.slug}`} className="hover:text-accent-hover hover:underline">
                            {agent.name}
                          </Link>
                        </h2>
                        <p className="break-words font-mono text-sm text-ink-secondary">{agent.slug}</p>
                      </div>
                      <Badge tone={agent.is_active ? "success" : "neutral"}>{agent.is_active ? "Active" : "Inactive"}</Badge>
                    </div>
                    <p className="flex-1 text-ink-secondary">{agent.description || "No description."}</p>
                    <p className="text-sm text-ink-secondary">
                      {agent.version ? `Version ${agent.version}` : "No active version"}
                      {agent.input_schema?.required?.length ? `. Needs ${agent.input_schema.required.join(", ")}` : ""}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <ButtonLink size="sm" href={`/agents/${agent.slug}`}>
                        Details<span className="sr-only"> of {agent.name}</span>
                      </ButtonLink>
                      {agent.is_active && agent.version && (
                        <ButtonLink size="sm" href={`/runs/new?agent=${agent.slug}`}>
                          <Play aria-hidden="true" className="h-4 w-4" />
                          Run<span className="sr-only"> {agent.name}</span>
                        </ButtonLink>
                      )}
                    </div>
                  </Card>
                </li>
              ))}
            </ul>
          )
        }
      </ApiContent>
    </ConsoleShell>
  );
}
