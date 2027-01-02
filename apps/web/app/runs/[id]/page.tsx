"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Check, FileText, RotateCcw, StopCircle, X } from "lucide-react";
import { useDecideApproval, type Decision } from "@/components/approvals/useDecideApproval";
import { ArtifactsTable } from "@/components/artifacts/ArtifactsTable";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { RunOutput } from "@/components/runs/RunOutput";
import { RunSteps } from "@/components/runs/RunSteps";
import { useRunStream, type StreamStatus } from "@/components/runs/useRunStream";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge, StatusBadge, type Tone } from "@/components/ui/Badge";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { CodeBlock, CopyButton, RefreshButton, Stat } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert } from "@/components/ui/Feedback";
import { Field, Input } from "@/components/ui/Field";
import { Tabs } from "@/components/ui/Tabs";
import { TestResults } from "@/components/testing/TestResults";
import { errorMessage, readJson } from "@/lib/api";
import { formatCost, formatDateTime, formatDuration, formatNumber, runDurationMs, shortId } from "@/lib/format";
import { agentLabel, isTerminal } from "@/lib/runs";
import type { Approval, Artifact, Page, Run, RunStep } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const STREAM: Record<StreamStatus, { label: string; tone: Tone }> = {
  connecting: { label: "Connecting…", tone: "neutral" },
  connected: { label: "Live", tone: "success" },
  reconnecting: { label: "Reconnecting…", tone: "warning" },
  closed: { label: "Updates ended", tone: "neutral" },
};

function ApprovalCard({ approval, onDecided }: { approval: Approval; onDecided: () => void }) {
  const { decide, deciding, error } = useDecideApproval();
  const [note, setNote] = useState("");
  const submit = async (decision: Decision) => {
    if (await decide(approval.id, decision, note)) onDecided();
  };
  return (
    <section aria-label="Approval needed" className="space-y-4 rounded-lg border border-warning-line bg-warning-soft p-4">
      <div>
        <h2 className="text-lg font-semibold">This run is waiting for your approval</h2>
        <p className="break-words text-ink-secondary">
          Action: <span className="font-mono text-sm">{approval.action_type}</span>
        </p>
      </div>
      <p className="whitespace-pre-wrap break-words rounded-md border border-line bg-surface p-3">{approval.prompt_text}</p>
      <Field label="Note (optional)">{(field) => <Input {...field} value={note} disabled={deciding !== null} onChange={(e) => setNote(e.target.value)} />}</Field>
      {error && <Alert tone="danger">The decision was not saved. {error}</Alert>}
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" data-testid="inline-approve-btn" loading={deciding === "approve"} disabled={deciding !== null} onClick={() => submit("approve")}>
          <Check aria-hidden="true" className="h-4 w-4" />
          Approve
        </Button>
        <Button variant="danger" data-testid="inline-reject-btn" loading={deciding === "reject"} disabled={deciding !== null} onClick={() => submit("reject")}>
          <X aria-hidden="true" className="h-4 w-4" />
          Reject
        </Button>
        <span className="text-sm text-ink-secondary">Rejecting cancels the run.</span>
      </div>
    </section>
  );
}

/** Cancel and Replay, each behind a confirmation. */
function RunAction({ run, onCancelled }: { run: Run; onCancelled: () => void }) {
  const router = useRouter();
  const { apiFetch } = useAuth();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [chooseModels, setChooseModels] = useState(false);
  const replay = isTerminal(run.status);

  const show = () => {
    setError(null);
    setOpen(true);
  };
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      const path = replay ? `/v1/runs/${run.id}/replay${chooseModels ? "?re_resolve=true" : ""}` : `/v1/runs/${run.id}/cancel`;
      const result = await readJson<Run>(await apiFetch(path, { method: "POST" }));
      if (!replay && result.status !== "cancelled") throw new Error(`The run had already ended (${result.status}).`);
      setOpen(false);
      if (replay) router.push(`/runs/${result.id}`);
      else onCancelled();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Button variant={replay ? "primary" : "danger"} onClick={show}>
        {replay ? <RotateCcw aria-hidden="true" className="h-4 w-4" /> : <StopCircle aria-hidden="true" className="h-4 w-4" />}
        {replay ? "Replay" : "Cancel run"}
      </Button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title={replay ? "Replay this run?" : "Cancel this run?"}
        footer={
          <>
            <Button onClick={() => setOpen(false)}>{replay ? "Close" : "Keep running"}</Button>
            <Button variant={replay ? "primary" : "danger"} loading={busy} onClick={confirm}>
              {replay ? "Start replay" : "Cancel run"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          {replay ? (
            <>
              <p>This starts a new run with the same agent version and input. It uses the same models as this run, unless you choose otherwise.</p>
              <label className="flex items-center gap-2">
                <input type="checkbox" className="h-4 w-4 accent-accent" checked={chooseModels} onChange={(e) => setChooseModels(e.target.checked)} />
                Pick the models again
              </label>
            </>
          ) : (
            <p>The run stops and cannot be resumed. You can replay it later.</p>
          )}
          {error && <Alert tone="danger">{error}</Alert>}
        </div>
      </Dialog>
    </>
  );
}

function useSecondsTick(active: boolean) {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [active]);
}

function RunView({ runId }: { runId: string }) {
  const run = useApi<Run>(`/v1/runs/${runId}`);
  const steps = useApi<RunStep[]>(`/v1/runs/${runId}/steps`);
  const approvals = useApi<Page<Approval>>(`/v1/approvals?run_id=${runId}&limit=100`);
  const artifacts = useApi<Page<Artifact>>(`/v1/artifacts?run_id=${runId}&limit=100`);
  const [chosenTab, setTab] = useState<string | null>(null);

  const refreshAll = useCallback(() => {
    void run.refresh();
    void steps.refresh();
    void approvals.refresh();
    void artifacts.refresh();
  }, [run.refresh, steps.refresh, approvals.refresh, artifacts.refresh]); // eslint-disable-line react-hooks/exhaustive-deps -- the functions are stable, their objects are not

  const isTestRun = ["api_test", "browser_test"].includes(run.data?.resolved_agent?.kind ?? "");
  const tab = chosenTab ?? (isTestRun ? "tests" : "steps");
  const active = run.data !== null && !isTerminal(run.data.status);
  const stream = useRunStream(runId, active, refreshAll);
  useSecondsTick(active);

  const pending = active ? approvals.data?.items.filter((a) => a.status === "pending") : [];
  const decided = approvals.data?.items.filter((a) => a.status !== "pending") ?? [];

  return (
    <ApiContent state={run} errorTitle="This run could not be loaded">
      {(data) => (
        <div className="space-y-6">
          <PageHeader
            title={agentLabel(data)}
            description={
              <span className="flex flex-wrap items-center gap-2">
                <StatusBadge status={data.status} />
                <span id="sse-live-badge" role="status">
                  <Badge tone={STREAM[stream].tone}>{STREAM[stream].label}</Badge>
                </span>
                <span className="inline-flex min-w-0 items-center font-mono text-sm">
                  <span className="break-all">{data.id}</span>
                  <CopyButton value={data.id} label="Copy run ID" />
                </span>
              </span>
            }
            actions={
              <>
                <RefreshButton onClick={refreshAll} loading={false} />
                <ButtonLink href={`/runs/${data.id}/report`} data-testid="run-report-link">
                  <FileText aria-hidden="true" className="h-4 w-4" />
                  Report
                </ButtonLink>
                <RunAction run={data} onCancelled={refreshAll} />
              </>
            }
          />

          {pending?.map((approval) => (
            <ApprovalCard key={approval.id} approval={approval} onDecided={refreshAll} />
          ))}
          {approvals.error && <Alert tone="warning">Approvals could not be loaded. {approvals.error}</Alert>}
          {data.error_message && (
            <Alert tone={data.status === "failed" ? "danger" : "warning"}>
              {data.error_code && <p className="font-mono text-sm">{data.error_code}</p>}
              <p className="break-words">{data.error_message}</p>
            </Alert>
          )}

          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Stat label="Agent version" value={data.resolved_agent?.version ?? "—"} hint={data.attempt > 1 ? `Attempt ${data.attempt}` : undefined} />
            <Stat label="Duration" value={formatDuration(runDurationMs(data))} hint={data.started_at ? `Started ${formatDateTime(data.started_at)}` : "Not started yet"} />
            <Stat label="Tokens" value={formatNumber(data.tokens_input + data.tokens_output)} hint={`${formatNumber(data.tokens_input)} in, ${formatNumber(data.tokens_output)} out`} />
            <Stat label="Cost" value={formatCost(data.cost_usd)} />
          </div>
          {data.replayed_from && (
            <p className="text-ink-secondary">
              Replay of run{" "}
              <Link href={`/runs/${data.replayed_from}`} className="font-mono text-sm text-accent-hover underline">
                {shortId(data.replayed_from)}
              </Link>
            </p>
          )}

          <Card>
            <Tabs
              label="Run details"
              value={tab}
              onChange={setTab}
              items={[
                ...(isTestRun ? [{ id: "tests", label: "Tests" }] : []),
                { id: "steps", label: `Steps (${steps.data?.length ?? "…"})` },
                { id: "output", label: "Output" },
                { id: "artifacts", label: `Artifacts (${artifacts.data?.total ?? "…"})` },
                { id: "input", label: "Input" },
                { id: "models", label: "Models" },
                ...(decided.length > 0 ? [{ id: "approvals", label: `Decisions (${decided.length})` }] : []),
                ...(data.error ? [{ id: "error", label: "Error details" }] : []),
              ]}
            >
              {tab === "tests" && <TestResults key={active ? "live" : "final"} runId={runId} active={active} artifacts={artifacts.data?.items ?? []} />}
              {tab === "steps" && (
                <ApiContent state={steps} errorTitle="Steps could not be loaded" rows={3}>
                  {(items) => <RunSteps steps={items} finished={!active} />}
                </ApiContent>
              )}
              {tab === "output" && <RunOutput run={data} />}
              {tab === "artifacts" && (
                <ApiContent state={artifacts} errorTitle="Artifacts could not be loaded" rows={3}>
                  {({ items, total }) =>
                    items.length === 0 ? (
                      <p className="py-8 text-center text-ink-secondary">{active ? "Files appear here when the run creates them." : "This run created no files."}</p>
                    ) : (
                      <>
                        <ArtifactsTable artifacts={items} />
                        {total > items.length && <p className="pt-3 text-sm text-ink-secondary">The newest {items.length} of {total} files are shown.</p>}
                      </>
                    )
                  }
                </ApiContent>
              )}
              {tab === "input" && <CodeBlock label="Input JSON" value={data.input_payload} />}
              {tab === "models" &&
                (Object.keys(data.resolved_models).length > 0 ? (
                  <CodeBlock label="Models chosen for this run" value={data.resolved_models} />
                ) : (
                  <p className="py-8 text-center text-ink-secondary">No models were recorded for this run.</p>
                ))}
              {tab === "approvals" && (
                <ul className="divide-y divide-line">
                  {decided.map((a) => (
                    <li key={a.id} className="space-y-1 py-3 first:pt-0 last:pb-0">
                      <p className="flex flex-wrap items-center gap-2">
                        <StatusBadge status={a.status} />
                        <span className="break-all font-mono text-sm">{a.action_type}</span>
                        <span className="text-sm text-ink-secondary">{formatDateTime(a.decided_at)}</span>
                      </p>
                      <p className="break-words">{a.prompt_text}</p>
                      {a.decision_note && <p className="break-words text-ink-secondary">Note: {a.decision_note}</p>}
                    </li>
                  ))}
                </ul>
              )}
              {tab === "error" && <CodeBlock label="Error JSON" value={data.error} />}
            </Tabs>
          </Card>
        </div>
      )}
    </ApiContent>
  );
}

export default function RunDetailPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <ConsoleShell>
      <RunView key={id} runId={id} />
    </ConsoleShell>
  );
}
