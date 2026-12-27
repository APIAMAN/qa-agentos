"use client";

import { useState } from "react";
import { useParams } from "next/navigation";
import { Play } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { DataTable } from "@/components/reports/DataTable";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge } from "@/components/ui/Badge";
import { ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { CodeBlock, DetailList } from "@/components/ui/Data";
import { Tabs } from "@/components/ui/Tabs";
import { formatDateTime, formatNumber } from "@/lib/format";
import type { AgentDetail, JsonSchema } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function SchemaTab({ schema, label }: { schema: JsonSchema | null; label: string }) {
  if (!schema) return <p className="py-8 text-center text-ink-secondary">This agent declares no {label.toLowerCase()}.</p>;
  return (
    <div className="space-y-4">
      <DataTable
        label={`${label} fields`}
        rows={Object.entries(schema.properties ?? {})}
        empty="The schema lists no fields."
        columns={[
          { header: "Field", cell: ([key]) => <span className="font-mono text-sm">{key}</span> },
          { header: "Type", cell: ([, f]) => (f.enum ? f.enum.join(", ") : ([] as string[]).concat(f.type ?? []).join(" or ") || null) },
          { header: "Required", cell: ([key]) => (schema.required?.includes(key) ? "Yes" : "No") },
          { header: "Description", cell: ([, f]) => f.description },
        ]}
      />
      <CodeBlock label={`${label} JSON Schema`} value={schema} />
    </div>
  );
}

export default function AgentPage() {
  const { slug } = useParams<{ slug: string }>();
  const agent = useApi<AgentDetail>(`/v1/agents/${encodeURIComponent(slug)}?include_inactive=true`);
  const [tab, setTab] = useState("input");

  return (
    <ConsoleShell>
      <ApiContent state={agent} errorTitle="This agent could not be loaded">
        {(data) => (
          <div className="space-y-6">
            <PageHeader
              title={data.name}
              description={data.description}
              actions={
                data.is_active &&
                data.version && (
                  <ButtonLink href={`/runs/new?agent=${data.slug}`} variant="primary">
                    <Play aria-hidden="true" className="h-4 w-4" />
                    Run agent
                  </ButtonLink>
                )
              }
            />
            <Card className="p-4">
              <DetailList
                className="lg:grid-cols-3"
                items={[
                  ["Status", <Badge key="status" tone={data.is_active ? "success" : "neutral"}>{data.is_active ? "Active" : "Inactive"}</Badge>],
                  ["Current version", data.version],
                  ["ID", <span key="slug" className="font-mono text-sm">{data.slug}</span>],
                  ["Kind", data.agent_type],
                  ["Tools", data.allowed_tools.join(", ") || "None"],
                  ["Permissions", data.permissions.join(", ") || "None"],
                ]}
              />
            </Card>
            <Card>
              <Tabs
                label="Agent details"
                value={tab}
                onChange={setTab}
                items={[
                  { id: "input", label: "Input" },
                  { id: "output", label: "Output" },
                  { id: "models", label: "Model needs" },
                  { id: "versions", label: `Versions (${data.versions.length})` },
                ]}
              >
                {tab === "input" && <SchemaTab schema={data.input_schema} label="Input" />}
                {tab === "output" && <SchemaTab schema={data.output_schema} label="Output" />}
                {tab === "models" && (
                  <DataTable
                    label="Model needs"
                    rows={Object.entries(data.model_requirements ?? {})}
                    empty="This agent has no model requirements."
                    columns={[
                      { header: "Purpose", cell: ([slot]) => slot },
                      { header: "Capabilities", cell: ([, r]) => r.capabilities?.join(", ") },
                      { header: "Smallest context", cell: ([, r]) => formatNumber(r.min_context_window), numeric: true },
                      { header: "Structured output", cell: ([, r]) => (r.structured_output ? "Required" : "Not required") },
                    ]}
                  />
                )}
                {tab === "versions" && (
                  <DataTable
                    label="Versions"
                    rows={data.versions}
                    empty="No versions."
                    columns={[
                      { header: "Version", cell: (v) => v.version },
                      { header: "Status", cell: (v) => <Badge tone={v.status === "active" ? "success" : "neutral"}>{v.status}</Badge> },
                      { header: "Prompt hash", cell: (v) => v.prompt_hash && <span className="font-mono text-sm">{v.prompt_hash.slice(0, 16)}</span> },
                      { header: "Created", cell: (v) => formatDateTime(v.created_at) },
                    ]}
                  />
                )}
              </Tabs>
            </Card>
          </div>
        )}
      </ApiContent>
    </ConsoleShell>
  );
}
