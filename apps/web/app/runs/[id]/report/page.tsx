"use client";

import { Suspense, useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Download, FileText, Share2 } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { BugSection } from "@/components/reports/BugSection";
import { DataTable } from "@/components/reports/DataTable";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Card, CardHeader, PageHeader } from "@/components/ui/Card";
import { CodeBlock, RefreshButton, Stat } from "@/components/ui/Data";
import { Alert, ErrorState, Skeleton } from "@/components/ui/Feedback";
import { Select } from "@/components/ui/Field";
import { errorMessage, readJson } from "@/lib/api";
import { fetchArtifact, useArtifactDownload } from "@/lib/artifacts";
import { formatBytes, formatCost, formatDateTime, formatDuration, formatNumber, shortId } from "@/lib/format";
import type { ReportVersion, RunReport } from "@/lib/types";
import { useQueryState } from "@/lib/useQueryState";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Card>
      <CardHeader title={title} />
      {children}
    </Card>
  );
}

function VerdictBadge({ verdict }: { verdict: string }) {
  return verdict === "incomplete" ? <Badge tone="warning">Not finished</Badge> : <StatusBadge status={verdict} />;
}

function ReportBody({ report, versions, runId, download, downloadingId }: { report: RunReport; versions: ReportVersion[]; runId: string } & Pick<ReturnType<typeof useArtifactDownload>, "download" | "downloadingId">) {
  const { run } = report;
  const { totals, by_model: byModel } = report.model_usage;
  const downloadButton = (id: string, filename: string, text: string) => (
    <Button key={id} size="sm" loading={downloadingId === id} onClick={() => download(id, filename)}>
      <Download aria-hidden="true" className="h-4 w-4" />
      {text}
      <span className="sr-only"> {filename}</span>
    </Button>
  );

  return (
    <>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Agent" value={run.agent.name ?? run.agent.slug ?? "—"} hint={run.agent.version && `Version ${run.agent.version}`} />
        <Stat label="Duration" value={formatDuration(run.duration_ms)} hint={run.finished_at ? `Finished ${formatDateTime(run.finished_at)}` : "Not finished"} />
        <Stat label="Model calls" value={formatNumber(totals.calls)} hint={`${formatNumber(totals.failed_calls)} failed, ${formatNumber(run.attempt_count)} run ${run.attempt_count === 1 ? "attempt" : "attempts"}`} />
        <Stat label="Cost" value={formatCost(totals.cost_usd)} hint={`${formatNumber(totals.tokens_input)} tokens in, ${formatNumber(totals.tokens_output)} out`} />
      </div>

      {report.error && (
        <Section title="Error">
          <div className="space-y-3 p-4">
            {report.error.code && <p className="font-mono text-sm">{report.error.code}</p>}
            {report.error.message && <p className="break-words">{report.error.message}</p>}
            {report.error.details && <CodeBlock label="Error details" value={report.error.details} />}
          </div>
        </Section>
      )}

      {report.bug && <BugSection bug={report.bug} />}

      <Section title="Steps">
        <DataTable
          label="Steps"
          rows={report.steps}
          empty="No steps were recorded."
          columns={[
            { header: "Step", cell: (s) => s.step_number, numeric: true },
            { header: "Attempt", cell: (s) => s.attempt, numeric: true },
            { header: "Node", cell: (s) => s.node },
            { header: "Type", cell: (s) => s.step_type },
            { header: "Status", cell: (s) => <StatusBadge status={s.status} /> },
            { header: "Time", cell: (s) => formatDuration(s.latency_ms), numeric: true },
            { header: "Tokens in", cell: (s) => formatNumber(s.tokens_input), numeric: true },
            { header: "Tokens out", cell: (s) => formatNumber(s.tokens_output), numeric: true },
            { header: "Error", cell: (s) => s.error && String(s.error.code ?? s.error.message ?? "Error") },
          ]}
        />
      </Section>

      <Section title="Model usage">
        <DataTable
          label="Model usage"
          rows={byModel}
          empty="No model calls were recorded."
          columns={[
            { header: "Purpose", cell: (m) => m.capability },
            { header: "Model", cell: (m) => m.gateway_model_key },
            { header: "Calls", cell: (m) => formatNumber(m.usage.calls), numeric: true },
            { header: "Failed", cell: (m) => formatNumber(m.usage.failed_calls), numeric: true },
            { header: "Tokens in", cell: (m) => formatNumber(m.usage.tokens_input), numeric: true },
            { header: "Tokens out", cell: (m) => formatNumber(m.usage.tokens_output), numeric: true },
            { header: "Cost", cell: (m) => formatCost(m.usage.cost_usd), numeric: true },
            { header: "Time", cell: (m) => formatDuration(m.usage.latency_ms), numeric: true },
          ]}
        />
      </Section>

      <Section title="Status history">
        <DataTable
          label="Status history"
          rows={report.status_timeline}
          empty="No status changes were recorded."
          columns={[
            { header: "Time", cell: (e) => e.at && new Date(e.at).toLocaleString() },
            { header: "From", cell: (e) => e.from_status && <StatusBadge status={e.from_status} /> },
            { header: "To", cell: (e) => <StatusBadge status={e.to_status} /> },
            { header: "Event", cell: (e) => e.event },
          ]}
        />
      </Section>

      <Section title="Attempts">
        <DataTable
          label="Attempts"
          rows={report.attempts}
          empty="The run needed one attempt, with no retries."
          columns={[
            { header: "Attempt", cell: (a) => a.attempt },
            { header: "Kind", cell: (a) => a.kind },
            { header: "Time", cell: (a) => formatDateTime(a.at) },
          ]}
        />
      </Section>

      <Section title="Approvals">
        <DataTable
          label="Approvals"
          rows={report.approvals}
          empty="This run asked for no approvals."
          columns={[
            { header: "Action", cell: (a) => a.action_type },
            { header: "Request", cell: (a) => a.prompt_text },
            { header: "Decision", cell: (a) => <StatusBadge status={a.status} /> },
            { header: "Note", cell: (a) => a.decision_note },
            { header: "Requested", cell: (a) => formatDateTime(a.created_at) },
            { header: "Decided", cell: (a) => formatDateTime(a.decided_at) },
          ]}
        />
      </Section>

      <Section title="Artifacts">
        <DataTable
          label="Artifacts"
          rows={report.artifacts}
          empty="This run created no files."
          columns={[
            { header: "Name", cell: (a) => a.name },
            { header: "Type", cell: (a) => a.artifact_type },
            { header: "Size", cell: (a) => formatBytes(a.file_size_bytes), numeric: true },
            { header: "SHA-256", cell: (a) => <span className="font-mono text-sm">{a.content_hash.slice(0, 12)}</span> },
            { header: "File", cell: (a) => downloadButton(a.id, a.name, "Download") },
          ]}
        />
      </Section>

      <Section title="Exported versions">
        <DataTable
          label="Exported versions"
          rows={versions}
          empty={run.is_final ? "Not exported yet. Exporting saves a fixed copy as JSON and HTML." : "You can export the report once the run has finished."}
          columns={[
            {
              header: "Version",
              cell: (v) => (
                <Link href={`/runs/${runId}/report?version=${v.version}`} className="font-medium text-accent-hover hover:underline">
                  Version {v.version}
                </Link>
              ),
            },
            { header: "Result", cell: (v) => <VerdictBadge verdict={v.verdict} /> },
            { header: "Created", cell: (v) => formatDateTime(v.created_at) },
            { header: "Content hash", cell: (v) => <span className="font-mono text-sm">{v.content_hash.slice(0, 12)}</span> },
            {
              header: "Files",
              cell: (v) => (
                <span className="flex gap-2">
                  {v.json_artifact && downloadButton(v.json_artifact.id, `report-${shortId(runId)}-v${v.version}.json`, "JSON")}
                  {v.html_artifact && downloadButton(v.html_artifact.id, `report-${shortId(runId)}-v${v.version}.html`, "HTML")}
                </span>
              ),
            },
          ]}
        />
      </Section>

      <p className="text-sm text-ink-secondary">
        Report format {report.schema_version}, generated {formatDateTime(report.generated_at)}
      </p>
    </>
  );
}

function RunReportView() {
  const { id: runId } = useParams<{ id: string }>();
  const versionParam = useSearchParams().get("version");
  const { update } = useQueryState();
  const { apiFetch } = useAuth();
  const { download, downloadingId, downloadError } = useArtifactDownload();
  const [report, setReport] = useState<RunReport | null>(null);
  const [versions, setVersions] = useState<ReportVersion[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [notice, setNotice] = useState<{ tone: "success" | "danger"; text: string } | null>(null);

  const load = useCallback(
    async (isCurrent: () => boolean = () => true, quiet = false) => {
      if (!quiet) {
        setLoading(true);
        setError(null);
      }
      try {
        const list = await readJson<ReportVersion[]>(await apiFetch(`/v1/runs/${runId}/reports`));
        let next: RunReport;
        if (versionParam) {
          // A version link shows exactly the JSON that was exported, not today's data.
          const selected = list.find((v) => String(v.version) === versionParam);
          if (!selected?.json_artifact) throw new Error(`This run has no report version ${versionParam}.`);
          next = JSON.parse(await (await fetchArtifact(apiFetch, selected.json_artifact.id)).text()) as RunReport;
        } else {
          next = await readJson<RunReport>(await apiFetch(`/v1/runs/${runId}/report`));
        }
        if (!isCurrent()) return;
        setVersions(list);
        setReport(next);
      } catch (err) {
        if (!isCurrent() || quiet) return; // a failed background refresh keeps what is shown
        setReport(null);
        setError(errorMessage(err));
      } finally {
        if (isCurrent()) setLoading(false);
      }
    },
    [apiFetch, runId, versionParam]
  );

  useEffect(() => {
    let current = true;
    setReport(null); // never show one version under another version's name
    void load(() => current);
    return () => {
      current = false;
    };
  }, [load]);

  // A live report of an unfinished run is still changing, and can be exported once the run ends.
  const unfinished = !versionParam && report !== null && !report.run.is_final;
  useEffect(() => {
    if (!unfinished) return;
    let current = true;
    const timer = setInterval(() => {
      if (!document.hidden) void load(() => current, true);
    }, 5000);
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [unfinished, load]);

  const exportVersion = async () => {
    setExporting(true);
    setNotice(null);
    try {
      const res = await apiFetch(`/v1/runs/${runId}/report:export`, { method: "POST" });
      const saved = await readJson<ReportVersion>(res);
      setNotice({ tone: "success", text: res.status === 201 ? `Saved as version ${saved.version}.` : `Nothing has changed since version ${saved.version}, so no new version was made.` });
      await load();
    } catch (err) {
      setNotice({ tone: "danger", text: `The report was not exported. ${errorMessage(err)}` });
    } finally {
      setExporting(false);
    }
  };

  const copyLink = async () => {
    // A link to the live report can change; prefer a fixed version when there is one.
    const latest = versions[versions.length - 1];
    const path = versionParam ? `/runs/${runId}/report?version=${versionParam}` : (latest?.report_url ?? `/runs/${runId}/report`);
    try {
      await navigator.clipboard.writeText(new URL(path, window.location.origin).href);
      setNotice({ tone: "success", text: versionParam || latest ? `Link to version ${versionParam ?? latest.version} copied.` : "Link to the live report copied." });
    } catch {
      setNotice({ tone: "danger", text: "The link could not be copied. Copy it from the address bar." });
    }
  };

  return (
    <div className="space-y-6" data-testid="run-report-page">
      <PageHeader
        title="Run report"
        description={
          <span className="flex flex-wrap items-center gap-2">
            {report && <VerdictBadge verdict={report.run.verdict} />}
            {versionParam && <Badge tone="accent">Version {versionParam}</Badge>}
            <span className="break-all font-mono text-sm">{runId}</span>
          </span>
        }
        actions={
          <>
            {versions.length > 0 && (
              <Select aria-label="Report version" value={versionParam ?? ""} onChange={(e) => update({ version: e.target.value || null })} className="w-auto">
                <option value="">Live report</option>
                {versions.map((v) => (
                  <option key={v.id} value={v.version}>
                    Version {v.version}
                  </option>
                ))}
              </Select>
            )}
            <RefreshButton onClick={() => load()} loading={loading} />
            <Button onClick={copyLink}>
              <Share2 aria-hidden="true" className="h-4 w-4" />
              Copy link
            </Button>
            {!versionParam && report?.run.is_final && (
              <Button variant="primary" loading={exporting} onClick={exportVersion}>
                {!exporting && <FileText aria-hidden="true" className="h-4 w-4" />}
                {exporting ? "Exporting…" : "Export version"}
              </Button>
            )}
          </>
        }
      />

      {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}
      {downloadError && <Alert tone="danger">{downloadError}</Alert>}

      {report ? (
        <ReportBody report={report} versions={versions} runId={runId} download={download} downloadingId={downloadingId} />
      ) : loading ? (
        <div role="status" data-testid="report-loading" className="space-y-4">
          <span className="sr-only">Loading report…</span>
          <Skeleton className="h-24" />
          <Skeleton className="h-64" />
        </div>
      ) : (
        <Card>
          <div data-testid="report-error">
            <ErrorState
              title="This report could not be loaded"
              description={error}
              onRetry={() => load()}
              action={versionParam && <ButtonLink href={`/runs/${runId}/report`}>Open the live report</ButtonLink>}
            />
          </div>
        </Card>
      )}
    </div>
  );
}

export default function RunReportPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <RunReportView />
      </Suspense>
    </ConsoleShell>
  );
}
