"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { Check, CheckSquare, X } from "lucide-react";
import { useDecideApproval, type Decision } from "@/components/approvals/useDecideApproval";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ApiContent } from "@/components/ui/ApiContent";
import { StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { FilterGroup, Pagination, RefreshButton } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert, EmptyState } from "@/components/ui/Feedback";
import { Field, Textarea } from "@/components/ui/Field";
import { formatDateTime, shortId } from "@/lib/format";
import type { Approval, Page } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useQueryState } from "@/lib/useQueryState";

const PAGE_SIZE = 20;
const FILTERS = [
  { value: "pending", label: "Pending" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "all", label: "All" },
];

function DecisionDialog({ target, onClose, onDecided }: { target: { approval: Approval; decision: Decision } | null; onClose: () => void; onDecided: (text: string) => void }) {
  const { decide, deciding, error, clearError } = useDecideApproval();
  const [note, setNote] = useState("");
  const approve = target?.decision === "approve";
  const close = () => {
    setNote("");
    clearError();
    onClose();
  };
  const confirm = async () => {
    if (!target || !(await decide(target.approval.id, target.decision, note))) return;
    onDecided(approve ? "Approved. The run continues." : "Rejected. The run was cancelled.");
    close();
  };
  return (
    <Dialog
      open={target !== null}
      onClose={close}
      title={approve ? "Approve this action?" : "Reject this action?"}
      footer={
        <>
          <Button onClick={close}>Close</Button>
          <Button variant={approve ? "primary" : "danger"} loading={deciding !== null} onClick={confirm}>
            {approve ? "Approve" : "Reject"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <p className="whitespace-pre-wrap break-words rounded-md border border-line bg-canvas p-3">{target?.approval.prompt_text}</p>
        <p>{approve ? "The run continues as soon as you approve." : "Rejecting cancels the run."}</p>
        <Field label="Note (optional)">{(field) => <Textarea {...field} value={note} onChange={(e) => setNote(e.target.value)} />}</Field>
        {error && <Alert tone="danger">The decision was not saved. {error}</Alert>}
      </div>
    </Dialog>
  );
}

function ApprovalsView() {
  const { user } = useAuth();
  const { params, update, page, setPage } = useQueryState();
  const status = params.get("status") ?? "pending";
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (status !== "all") query.set("status", status);
  const approvals = useApi<Page<Approval>>(`/v1/approvals?${query}`, 15_000);
  const [target, setTarget] = useState<{ approval: Approval; decision: Decision } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const open = (approval: Approval, decision: Decision) => {
    setNotice(null);
    setTarget({ approval, decision });
  };

  return (
    <>
      <PageHeader title="Approvals" description="Actions that agents may take only after a person agrees." actions={<RefreshButton onClick={approvals.reload} loading={approvals.loading} />} />
      {notice && <Alert tone="success">{notice}</Alert>}
      <Card>
        <div className="border-b border-line p-3">
          <FilterGroup label="Status" options={FILTERS} value={status} onChange={(value) => update({ status: value === "pending" ? null : value, page: null })} />
        </div>
        <ApiContent state={approvals} errorTitle="Approvals could not be loaded" rows={3}>
          {({ items, total }) => (
            <>
              {items.length === 0 ? (
                <EmptyState
                  icon={<CheckSquare className="h-8 w-8" />}
                  title={status === "pending" ? "Nothing to approve" : "No approvals here"}
                  description={status === "pending" ? "Runs that need a decision appear here." : "Choose another status to see more."}
                />
              ) : (
                <ul className="divide-y divide-line">
                  {items.map((a) => (
                    <li key={a.id} className="flex flex-col gap-3 p-4 md:flex-row md:items-start md:justify-between md:gap-6">
                      <div className="min-w-0 space-y-1.5">
                        <p className="flex flex-wrap items-center gap-2">
                          <StatusBadge status={a.status} />
                          <span className="break-all font-mono text-sm">{a.action_type}</span>
                        </p>
                        <p className="whitespace-pre-wrap break-words">{a.prompt_text}</p>
                        {a.run_summary && <p className="break-words text-sm text-ink-secondary">{a.run_summary}</p>}
                        {a.decision_note && <p className="break-words text-ink-secondary">Note: {a.decision_note}</p>}
                        <p className="text-sm text-ink-secondary">
                          <Link href={`/runs/${a.run_id}`} className="text-accent-hover underline">
                            Run {shortId(a.run_id)}
                          </Link>
                          {`, requested ${formatDateTime(a.created_at)}`}
                          {a.decided_at && `, decided ${formatDateTime(a.decided_at)}`}
                          {a.decision_by && ` by ${a.decision_by === user?.id ? "you" : `user ${shortId(a.decision_by)}`}`}
                        </p>
                      </div>
                      {a.status === "pending" && (
                        <div className="flex shrink-0 gap-2">
                          <Button size="sm" variant="primary" data-testid="approve-action-btn" onClick={() => open(a, "approve")}>
                            <Check aria-hidden="true" className="h-4 w-4" />
                            Approve
                          </Button>
                          <Button size="sm" data-testid="reject-action-btn" onClick={() => open(a, "reject")}>
                            <X aria-hidden="true" className="h-4 w-4" />
                            Reject
                          </Button>
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              {total > 0 && <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />}
            </>
          )}
        </ApiContent>
      </Card>
      <DecisionDialog
        target={target}
        onClose={() => setTarget(null)}
        onDecided={(text) => {
          setNotice(text);
          void approvals.refresh();
        }}
      />
    </>
  );
}

export default function ApprovalsPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <ApprovalsView />
      </Suspense>
    </ConsoleShell>
  );
}
