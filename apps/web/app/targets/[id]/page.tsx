"use client";

import { useState } from "react";
import { useParams } from "next/navigation";
import { Pencil, Play } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { Credentials } from "@/components/testing/Credentials";
import { TargetFormDialog } from "@/components/testing/TargetForm";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge } from "@/components/ui/Badge";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { DetailList } from "@/components/ui/Data";
import { Alert } from "@/components/ui/Feedback";
import { errorMessage, readJson } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { Target } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function TargetView({ id }: { id: string }) {
  const { apiFetch } = useAuth();
  const target = useApi<Target>(`/v1/targets/${id}`);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const setActive = async (active: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await readJson<Target>(await apiFetch(`/v1/targets/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ is_active: active }) }));
      await target.refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <ApiContent state={target} errorTitle="This target could not be loaded">
      {(t) => (
        <div className="space-y-6">
          <PageHeader
            title={t.name}
            description={
              <span className="flex flex-wrap items-center gap-2">
                <Badge>{t.environment}</Badge>
                {!t.is_active && <Badge tone="warning">Disabled</Badge>}
                {t.description && <span>{t.description}</span>}
              </span>
            }
            actions={
              <>
                <Button loading={busy} onClick={() => setActive(!t.is_active)}>
                  {t.is_active ? "Disable" : "Enable"}
                </Button>
                <Button onClick={() => setEditing(true)}>
                  <Pencil aria-hidden="true" className="h-4 w-4" />
                  Change
                </Button>
                {t.is_active && (
                  <ButtonLink variant="primary" href={`/runs/new?agent=api-tester&target_id=${t.id}`}>
                    <Play aria-hidden="true" className="h-4 w-4" />
                    Test an API
                  </ButtonLink>
                )}
              </>
            }
          />
          {error && <Alert tone="danger">The target was not changed. {error}</Alert>}
          <Card className="p-4">
            <DetailList
              items={[
                ["Addresses", <span key="a" className="break-all font-mono text-sm">{t.allowed_origins.join(", ")}</span>],
                ["Methods", <span key="m" className="font-mono text-sm">{t.allowed_methods.join(", ")}</span>],
                ["Changing data", t.allow_state_changes ? "Allowed, after an approval of each plan" : "Not allowed"],
                ["Private network", t.allow_private_network ? "Allowed" : "Not allowed"],
                ["Longest test run", `${Math.round(t.limits.job_timeout_ms / 1000)} seconds`],
                ["Last changed", formatDateTime(t.updated_at)],
              ]}
            />
          </Card>
          <Credentials targetId={t.id} />
          {editing && (
            <TargetFormDialog
              target={t}
              onClose={() => setEditing(false)}
              onSaved={() => {
                setEditing(false);
                void target.refresh();
              }}
            />
          )}
        </div>
      )}
    </ApiContent>
  );
}

export default function TargetPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <ConsoleShell>
      <TargetView key={id} id={id} />
    </ConsoleShell>
  );
}
