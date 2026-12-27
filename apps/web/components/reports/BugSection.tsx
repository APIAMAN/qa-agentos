import Link from "next/link";
import { Badge, SeverityBadge } from "@/components/ui/Badge";
import { Card, CardHeader } from "@/components/ui/Card";
import { DetailList } from "@/components/ui/Data";
import { Alert } from "@/components/ui/Feedback";
import { formatDateTime } from "@/lib/format";
import type { BugReport } from "@/lib/types";
import { DataTable } from "./DataTable";

export function BugSection({ bug }: { bug: BugReport }) {
  const percent = (value: number | null | undefined) => (value === null || value === undefined ? null : `${Math.round(value * 100)}%`);
  return (
    <Card>
      <CardHeader title="Bug analysis" />
      <div className="space-y-5 p-4">
        <div className="space-y-2">
          <h3 className="break-words text-lg font-semibold">{bug.title}</h3>
          <div className="flex flex-wrap gap-2">
            <SeverityBadge severity={bug.severity} />
            <Badge>{bug.category.replace(/_/g, " ")}</Badge>
            {bug.is_duplicate && <Badge tone="accent">Duplicate</Badge>}
          </div>
        </div>
        {!bug.grounded && <Alert tone="warning">The evidence could not be matched to the log. Check this analysis before you act on it.</Alert>}
        <p className="break-words">{bug.summary}</p>
        <DetailList
          items={[
            ["Likely root cause", bug.root_cause],
            ["Affected component", bug.affected_component],
            ["Model confidence", percent(bug.confidence)],
            ["Error signature", bug.signature && <span className="font-mono text-sm">{bug.signature}</span>],
            ["Bug group", bug.cluster && `${bug.cluster.title} (${bug.cluster.report_count} ${bug.cluster.report_count === 1 ? "report" : "reports"})`],
            ["Matched by", bug.match?.method && [bug.match.method.replace(/_/g, " "), percent(bug.match.similarity)].filter(Boolean).join(", ")],
          ]}
        />
        {bug.repro_steps.length > 0 && (
          <div>
            <h3 className="font-semibold">Steps to reproduce</h3>
            <ol className="list-decimal pl-5">
              {bug.repro_steps.map((step, i) => (
                <li key={i} className="break-words">
                  {step}
                </li>
              ))}
            </ol>
          </div>
        )}
      </div>
      <h3 className="border-t border-line px-4 py-3 font-semibold">Evidence</h3>
      <DataTable
        label="Evidence"
        rows={bug.evidence}
        empty="No evidence was recorded."
        columns={[
          { header: "Signature", cell: (e) => e.signature && <span className="font-mono text-sm">{e.signature}</span> },
          { header: "Detail", cell: (e) => e.detail },
        ]}
      />
      <h3 className="border-t border-line px-4 py-3 font-semibold">Related bugs</h3>
      <DataTable
        label="Related bugs"
        rows={bug.related_bugs}
        empty="No other reports in this bug group."
        columns={[
          {
            header: "Title",
            cell: (r) => (
              <Link href={`/runs/${r.run_id}/report`} className="font-medium text-accent-hover hover:underline">
                {r.title}
              </Link>
            ),
          },
          { header: "Severity", cell: (r) => <SeverityBadge severity={r.severity} /> },
          { header: "Created", cell: (r) => formatDateTime(r.created_at) },
        ]}
      />
    </Card>
  );
}
