"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { Bot } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { RunLauncherForm } from "@/components/runs/RunLauncherForm";
import { ApiContent } from "@/components/ui/ApiContent";
import { ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/Feedback";
import type { Agent } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function RunLauncherView() {
  const params = useSearchParams(); // ?agent=<slug>, and any input field, e.g. ?log_artifact_id=<id>
  const { selectedProject } = useAuth();
  const agents = useApi<Agent[]>("/v1/agents");

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <PageHeader title="New run" description={selectedProject ? `The run is created in ${selectedProject.name}.` : undefined} />
      <ApiContent state={agents} errorTitle="Agents could not be loaded">
        {(list) =>
          list.length > 0 ? (
            <RunLauncherForm agents={list} initialSlug={params.get("agent")} preset={Object.fromEntries(params)} />
          ) : (
            <Card>
              <EmptyState icon={<Bot className="h-8 w-8" />} title="No active agents" description="There is no active agent to run." action={<ButtonLink href="/agents">View agents</ButtonLink>} />
            </Card>
          )
        }
      </ApiContent>
    </div>
  );
}

export default function RunLauncherPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <RunLauncherView />
      </Suspense>
    </ConsoleShell>
  );
}
