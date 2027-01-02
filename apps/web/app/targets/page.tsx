"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Crosshair, Plus } from "lucide-react";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { TargetFormDialog } from "@/components/testing/TargetForm";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { Pagination, RefreshButton } from "@/components/ui/Data";
import { EmptyState } from "@/components/ui/Feedback";
import { Table, Td, Th } from "@/components/ui/Table";
import type { Page, Target } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useQueryState } from "@/lib/useQueryState";

const PAGE_SIZE = 20;

function TargetsView() {
  const router = useRouter();
  const { page, setPage } = useQueryState();
  const targets = useApi<Page<Target>>(`/v1/targets?limit=${PAGE_SIZE}&offset=${(page - 1) * PAGE_SIZE}`);
  const [creating, setCreating] = useState(false);
  const create = (
    <Button variant="primary" onClick={() => setCreating(true)}>
      <Plus aria-hidden="true" className="h-4 w-4" />
      New target
    </Button>
  );

  return (
    <>
      <PageHeader
        title="Test targets"
        description="Systems that tests may reach, and what they may do there."
        actions={
          <>
            <RefreshButton onClick={targets.reload} loading={targets.loading} />
            {create}
          </>
        }
      />
      <Card>
        <ApiContent state={targets} errorTitle="Targets could not be loaded">
          {({ items, total }) =>
            total === 0 ? (
              <EmptyState icon={<Crosshair className="h-8 w-8" />} title="No targets yet" description="Add the address of a test environment to run API tests on it." action={create} />
            ) : (
              <>
                <Table label="Test targets">
                  <thead>
                    <tr>
                      <Th>Name</Th>
                      <Th className="hidden sm:table-cell">Environment</Th>
                      <Th className="hidden lg:table-cell">Addresses</Th>
                      <Th>Tests may</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((t) => (
                      <tr key={t.id} className="hover:bg-canvas">
                        <Td className="min-w-32">
                          <Link href={`/targets/${t.id}`} className="break-words font-medium text-accent-hover hover:underline">
                            {t.name}
                          </Link>{" "}
                          {!t.is_active && <Badge>Disabled</Badge>}
                        </Td>
                        <Td className="hidden sm:table-cell">{t.environment}</Td>
                        <Td className="hidden break-all font-mono text-sm lg:table-cell">{t.allowed_origins.join(", ")}</Td>
                        <Td>
                          <Badge tone={t.allow_state_changes ? "warning" : "neutral"}>{t.allow_state_changes ? "Change data" : "Only read"}</Badge>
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
      {creating && <TargetFormDialog onClose={() => setCreating(false)} onSaved={(target) => router.push(`/targets/${target.id}`)} />}
    </>
  );
}

export default function TargetsPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <TargetsView />
      </Suspense>
    </ConsoleShell>
  );
}
