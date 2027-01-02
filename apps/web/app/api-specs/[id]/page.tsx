"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Play } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge } from "@/components/ui/Badge";
import { ButtonLink } from "@/components/ui/Button";
import { Card, CardHeader, PageHeader } from "@/components/ui/Card";
import { DetailList } from "@/components/ui/Data";
import { Alert } from "@/components/ui/Feedback";
import { Table, Td, Th } from "@/components/ui/Table";
import { formatDateTime } from "@/lib/format";
import type { ApiOperation, ApiSpec, Page } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const needsLogin = (operation: ApiOperation) => operation.security.length > 0 && !operation.security.some((needs) => needs.length === 0);

function Versions({ spec }: { spec: ApiSpec }) {
  const versions = useApi<Page<ApiSpec>>(`/v1/api-specs?latest=false&limit=100&name=${encodeURIComponent(spec.name)}`);
  const others = versions.data?.items.filter((v) => v.id !== spec.id) ?? [];
  if (others.length === 0) return <>{spec.version}</>;
  return (
    <>
      {spec.version} (others:{" "}
      {others.map((v, i) => (
        <span key={v.id}>
          {i > 0 && ", "}
          <Link href={`/api-specs/${v.id}`} className="text-accent-hover underline">
            {v.version}
          </Link>
        </span>
      ))}
      )
    </>
  );
}

function ApiSpecView({ id }: { id: string }) {
  const spec = useApi<ApiSpec>(`/v1/api-specs/${id}`);
  const operations = useApi<{ items: ApiOperation[] }>(`/v1/api-specs/${id}/operations`);
  return (
    <ApiContent state={spec} errorTitle="This API description could not be loaded">
      {(s) => (
        <div className="space-y-6">
          <PageHeader
            title={s.name}
            description={`${s.title} ${s.api_version}`}
            actions={
              <ButtonLink variant="primary" href={`/runs/new?agent=api-tester&api_spec_id=${s.id}`}>
                <Play aria-hidden="true" className="h-4 w-4" />
                Test this API
              </ButtonLink>
            }
          />
          <Card className="p-4">
            <DetailList
              items={[
                ["Version", <Versions key="v" spec={s} />],
                ["Uploaded", formatDateTime(s.created_at)],
                ["Addresses in the document", s.servers.length > 0 ? <span key="s" className="break-all font-mono text-sm">{s.servers.join(", ")}</span> : "None"],
                ["Login methods", s.security_schemes.join(", ") || "None"],
                ["Format", `OpenAPI ${s.openapi_version}`],
              ]}
            />
          </Card>
          {s.warnings.length > 0 && (
            <Alert tone="warning">
              <p className="font-medium">Parts of this document are not used</p>
              <ul className="list-disc pl-5">
                {s.warnings.map((warning) => (
                  <li key={warning} className="break-words">
                    {warning}
                  </li>
                ))}
              </ul>
            </Alert>
          )}
          <Card>
            <CardHeader title={`Operations (${s.operation_count})`} />
            <ApiContent state={operations} errorTitle="Operations could not be loaded">
              {({ items }) => (
                <Table label="Operations">
                  <thead>
                    <tr>
                      <Th>Method</Th>
                      <Th>Path</Th>
                      <Th className="hidden md:table-cell">Summary</Th>
                      <Th>Login</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((o) => (
                      <tr key={o.operation_id}>
                        <Td className="font-mono text-sm font-medium">{o.method}</Td>
                        <Td className="break-all">
                          <span className="font-mono text-sm">{o.path}</span>
                          {o.unsupported.length > 0 && <p className="break-words text-sm text-warning">Cannot be tested: {o.unsupported.join("; ")}</p>}
                        </Td>
                        <Td className="hidden text-ink-secondary md:table-cell">{o.summary}</Td>
                        <Td>{needsLogin(o) ? <Badge>{o.security.map((needs) => needs.map((n) => n.scheme).join(" + ")).join(" or ")}</Badge> : <span className="text-ink-secondary">None</span>}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )}
            </ApiContent>
          </Card>
        </div>
      )}
    </ApiContent>
  );
}

export default function ApiSpecPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <ConsoleShell>
      <ApiSpecView key={id} id={id} />
    </ConsoleShell>
  );
}
