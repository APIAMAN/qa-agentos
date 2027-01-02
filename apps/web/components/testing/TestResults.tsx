"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Download, Save } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ApiContent } from "@/components/ui/ApiContent";
import { StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { FilterGroup, Pagination } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert } from "@/components/ui/Feedback";
import { Field, Input } from "@/components/ui/Field";
import { errorMessage, readJson, toApiError } from "@/lib/api";
import { formatDuration } from "@/lib/format";
import { useApi } from "@/lib/useApi";
import type { Artifact, TestCaseResult, TestResults as Results, TestSuite } from "@/lib/types";
import { ArtifactsTable } from "@/components/artifacts/ArtifactsTable";

const PAGE_SIZE = 50;
const FILTERS = [
  { value: "", label: "All" },
  { value: "failed", label: "Failed" },
  { value: "error", label: "Errors" },
  { value: "inconclusive", label: "Inconclusive" },
  { value: "passed", label: "Passed" },
];

function SaveSuite({ runId }: { runId: string }) {
  const router = useRouter();
  const { apiFetch } = useAuth();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) {
      setError("Enter a name.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const headers = { "Content-Type": "application/json" };
      const suite = await readJson<TestSuite>(await apiFetch("/v1/test-suites", { method: "POST", headers, body: JSON.stringify({ name, run_id: runId }) }));
      router.push(`/test-suites/${suite.id}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        <Save aria-hidden="true" className="h-4 w-4" />
        Save as suite
      </Button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title="Save these tests"
        footer={
          <>
            <Button onClick={() => setOpen(false)}>Close</Button>
            <Button variant="primary" loading={busy} onClick={save}>
              Save
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <p>A suite runs exactly these tests again, without a model. Saving under a name that exists adds a version.</p>
          <Field label="Name" required>
            {(field) => <Input {...field} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
          </Field>
          {error && <Alert tone="danger">The suite was not saved. {error}</Alert>}
        </div>
      </Dialog>
    </>
  );
}

function JUnitButton({ runId }: { runId: string }) {
  const { apiFetch } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/v1/runs/${runId}/test-results/junit`);
      if (!res.ok) throw await toApiError(res);
      const url = URL.createObjectURL(await res.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `junit-${runId}.xml`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000); // some browsers read it after click() returns
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button size="sm" loading={busy} onClick={download}>
        {!busy && <Download aria-hidden="true" className="h-4 w-4" />}
        JUnit XML
      </Button>
      {error && <Alert tone="danger">The file could not be downloaded. {error}</Alert>}
    </>
  );
}

function CaseRow({ result, files }: { result: TestCaseResult; files: Artifact[] }) {
  const failed = result.assertions.filter((a) => !a.passed);
  return (
    <li>
      <details>
        <summary className="flex cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 hover:bg-canvas">
          <StatusBadge status={result.status} />
          <span className="min-w-0 flex-1 basis-60 break-words">{result.title}</span>
          <span className="text-sm tabular-nums text-ink-secondary">{formatDuration(result.duration_ms)}</span>
        </summary>
        <div className="space-y-3 px-4 pb-4 pt-1">
          <p className="break-all font-mono text-sm text-ink-secondary">{result.case_id}</p>
          {result.failure?.message && <p className="whitespace-pre-wrap break-words">{result.failure.message}</p>}
          {result.retries > 0 && <p className="text-sm text-ink-secondary">Repeated {result.retries} time(s) because of connection problems.</p>}
          <p className="text-sm text-ink-secondary">
            {result.assertions.length === 0 ? "No checks were carried out." : `${result.assertions.length - failed.length} of ${result.assertions.length} checks passed.`}
          </p>
          {files.length > 0 && <ArtifactsTable artifacts={files} />}
        </div>
      </details>
    </li>
  );
}

/** The cases of a test run: verdict, what was left out, and the evidence of each failure. */
export function TestResults({ runId, active, artifacts }: { runId: string; active: boolean; artifacts: Artifact[] }) {
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (status) query.set("status", status);
  const results = useApi<Results>(`/v1/runs/${runId}/test-results?${query}`, active ? 5000 : undefined);

  return (
    <ApiContent state={results} errorTitle="Test results could not be loaded" rows={3}>
      {({ executions, items, total, notes }) => {
        const latest = executions.at(-1);
        if (!latest) return <p className="py-8 text-center text-ink-secondary">{active ? "Results appear here when the tests have started." : "This run did not start any tests."}</p>;
        return (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="flex flex-wrap items-center gap-2">
                <StatusBadge status={latest.verdict ?? latest.status} />
                <span>
                  {Object.entries(latest.counts)
                    .map(([name, count]) => `${count} ${name.replace(/_/g, " ")}`)
                    .join(", ")}{" "}
                  on {latest.target_name}
                </span>
              </p>
              <div className="flex flex-wrap gap-2">
                <JUnitButton runId={runId} />
                <SaveSuite runId={runId} />
              </div>
            </div>
            {latest.error?.message && <Alert tone="warning">{latest.error.message}</Alert>}
            <FilterGroup
              label="Result"
              options={FILTERS}
              value={status}
              onChange={(next) => {
                setStatus(next);
                setPage(1);
              }}
            />
            {items.length > 0 ? (
              <ul className="divide-y divide-line rounded-lg border border-line">
                {items.map((item) => (
                  <CaseRow key={item.case_id} result={item} files={artifacts.filter((a) => a.name.startsWith(`case-${String(item.position).padStart(3, "0")}-`))} />
                ))}
              </ul>
            ) : (
              <p className="py-8 text-center text-ink-secondary">No case has this result.</p>
            )}
            {total > PAGE_SIZE && <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />}
            {notes.length > 0 && (
              <details className="rounded-lg border border-line px-4 py-3">
                <summary className="cursor-pointer font-medium">What these tests do not cover ({notes.length})</summary>
                <ul className="list-disc space-y-1 pl-5 pt-2 text-ink-secondary">
                  {notes.map((note) => (
                    <li key={note} className="break-words">
                      {note}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            <p className="text-sm text-ink-secondary">
              Saved suites are listed under{" "}
              <Link href="/test-suites" className="text-accent-hover underline">
                Test suites
              </Link>
              .
            </p>
          </div>
        );
      }}
    </ApiContent>
  );
}
