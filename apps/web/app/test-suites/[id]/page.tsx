"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { RunSuiteButton } from "@/components/testing/RunSuiteButton";
import { ApiContent } from "@/components/ui/ApiContent";
import { Card, CardHeader, PageHeader } from "@/components/ui/Card";
import { formatDateTime, shortId } from "@/lib/format";
import type { TestSuiteDetail } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function TestSuiteView({ id }: { id: string }) {
  const suite = useApi<TestSuiteDetail>(`/v1/test-suites/${id}`);
  return (
    <ApiContent state={suite} errorTitle="This test suite could not be loaded">
      {(s) => (
        <div className="space-y-6">
          <PageHeader
            title={s.name}
            description={
              <>
                Version {s.version}, saved {formatDateTime(s.created_at)}
                {s.source_run_id && (
                  <>
                    {" "}
                    from run{" "}
                    <Link href={`/runs/${s.source_run_id}`} className="font-mono text-sm text-accent-hover underline">
                      {shortId(s.source_run_id)}
                    </Link>
                  </>
                )}
              </>
            }
            actions={<RunSuiteButton suite={s} />}
          />
          <Card>
            <CardHeader title={`Tests (${s.case_count})`} description="In the order they run." />
            <ol className="divide-y divide-line">
              {s.cases.map((c) => (
                <li key={c.case_id} className="px-4 py-2.5">
                  <p className="break-words">{c.description}</p>
                  <p className="break-all font-mono text-sm text-ink-secondary">{c.case_id}</p>
                </li>
              ))}
            </ol>
          </Card>
        </div>
      )}
    </ApiContent>
  );
}

export default function TestSuitePage() {
  const { id } = useParams<{ id: string }>();
  return (
    <ConsoleShell>
      <TestSuiteView key={id} id={id} />
    </ConsoleShell>
  );
}
