"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Play } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { TargetPicker } from "@/components/runs/ApiTestPickers";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Alert } from "@/components/ui/Feedback";
import { Field } from "@/components/ui/Field";
import { errorMessage, readJson } from "@/lib/api";
import type { Run, TestSuite } from "@/lib/types";

/** Starts a saved suite, by default on the target where its tests ran first. */
export function RunSuiteButton({ suite, size }: { suite: TestSuite; size?: "sm" }) {
  const router = useRouter();
  const { apiFetch } = useAuth();
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState(suite.target_id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = JSON.stringify({ target_id: target || suite.target_id });
      const run = await readJson<Run>(await apiFetch(`/v1/test-suites/${suite.id}/runs`, { method: "POST", headers: { "Content-Type": "application/json" }, body }));
      router.push(`/runs/${run.id}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <>
      <Button size={size} variant={size ? "secondary" : "primary"} aria-label={size && `Run ${suite.name}`} onClick={() => setOpen(true)}>
        <Play aria-hidden="true" className="h-4 w-4" />
        Run
      </Button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title={`Run ${suite.name}`}
        footer={
          <>
            <Button onClick={() => setOpen(false)}>Close</Button>
            <Button variant="primary" loading={busy} onClick={start}>
              Start run
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <p>The {suite.case_count} saved tests run again, without a model. If the target allows changes, the run first waits for an approval.</p>
          <Field label="Target" hint="Another target needs credentials with the same names.">
            {(field) => <TargetPicker field={field} value={target} onChange={setTarget} />}
          </Field>
          {error && <Alert tone="danger">The run was not started. {error}</Alert>}
        </div>
      </Dialog>
    </>
  );
}
