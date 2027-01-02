"use client";

import { Suspense } from "react";
import Link from "next/link";
import { ListChecks } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { RunSuiteButton } from "@/components/testing/RunSuiteButton";
import { ApiContent } from "@/components/ui/ApiContent";
import { ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { Pagination, RefreshButton } from "@/components/ui/Data";
import { EmptyState } from "@/components/ui/Feedback";
import { Table, Td, Th } from "@/components/ui/Table";
import { formatDateTime } from "@/lib/format";
import type { Page, TestSuite } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useQueryState } from "@/lib/useQueryState";

const PAGE_SIZE = 20;

function TestSuitesView() {
  const { page, setPage } = useQueryState();
  const suites = useApi<Page<TestSuite>>(`/v1/test-suites?limit=${PAGE_SIZE}&offset=${(page - 1) * PAGE_SIZE}`);
  return (
    <>
      <PageHeader
        title="Test suites"
        description="Saved tests that run again exactly as they are, without a model."
        actions={<RefreshButton onClick={suites.reload} loading={suites.loading} />}
      />
      <Card>
        <ApiContent state={suites} errorTitle="Test suites could not be loaded">
          {({ items, total }) =>
            total === 0 ? (
              <EmptyState
                icon={<ListChecks className="h-8 w-8" />}
                title="No test suites yet"
                description="Run the API Tester, then choose “Save as suite” in the Tests tab of the run."
                action={<ButtonLink href="/runs/new?agent=api-tester">Test an API</ButtonLink>}
              />
            ) : (
              <>
                <Table label="Test suites">
                  <thead>
                    <tr>
                      <Th>Name</Th>
                      <Th numeric>Version</Th>
                      <Th numeric>Tests</Th>
                      <Th className="hidden md:table-cell">Saved</Th>
                      <Th>
                        <span className="sr-only">Actions</span>
                      </Th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((s) => (
                      <tr key={s.id} className="hover:bg-canvas">
                        <Td className="w-full min-w-32">
                          <Link href={`/test-suites/${s.id}`} className="break-words font-medium text-accent-hover hover:underline">
                            {s.name}
                          </Link>
                        </Td>
                        <Td numeric>{s.version}</Td>
                        <Td numeric>{s.case_count}</Td>
                        <Td className="hidden whitespace-nowrap text-ink-secondary md:table-cell">{formatDateTime(s.created_at)}</Td>
                        <Td className="text-right">
                          <RunSuiteButton suite={s} size="sm" />
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
                <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />
              </>
            )
          }
        </ApiContent>
      </Card>
    </>
  );
}

export default function TestSuitesPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <TestSuitesView />
      </Suspense>
    </ConsoleShell>
  );
}
