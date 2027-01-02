"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { FileCode2, Upload } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ApiContent } from "@/components/ui/ApiContent";
import { Button } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { Pagination, RefreshButton } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert, EmptyState } from "@/components/ui/Feedback";
import { Field, Input } from "@/components/ui/Field";
import { Table, Td, Th } from "@/components/ui/Table";
import { ApiError, errorMessage, readJson } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { ApiSpec, Page } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useQueryState } from "@/lib/useQueryState";

const PAGE_SIZE = 20;
const MAX_BYTES = 8 * 1024 * 1024; // the API counts characters and has the last word

interface Problem {
  path?: string;
  message?: string;
}

function UploadDialog({ onClose, onUploaded }: { onClose: () => void; onUploaded: (spec: ApiSpec) => void }) {
  const { apiFetch } = useAuth();
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);

  const upload = async () => {
    setError(null);
    setProblems([]);
    if (!file || !name.trim()) return setError("Choose a file and enter a name.");
    if (file.size > MAX_BYTES) return setError("This file is too large.");
    setBusy(true);
    try {
      const body = JSON.stringify({ name, document: await file.text() });
      onUploaded(await readJson<ApiSpec>(await apiFetch("/v1/api-specs", { method: "POST", headers: { "Content-Type": "application/json" }, body })));
    } catch (err) {
      setError(errorMessage(err));
      if (err instanceof ApiError && Array.isArray(err.details)) setProblems(err.details as Problem[]);
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title="Upload an API description"
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" loading={busy} onClick={upload}>
            {busy ? "Uploading…" : "Upload"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="File" hint="OpenAPI 3.0 or 3.1, as JSON or YAML." required>
          {(field) => (
            <Input
              {...field}
              type="file"
              accept=".json,.yaml,.yml,application/json"
              className="h-auto py-1.5"
              onChange={(e) => {
                const chosen = e.target.files?.[0] ?? null;
                setFile(chosen);
                if (chosen && !name) setName(chosen.name.replace(/\.(json|ya?ml)$/i, ""));
              }}
            />
          )}
        </Field>
        <Field label="Name" hint="Uploading the same name again adds a version." required>
          {(field) => <Input {...field} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
        </Field>
        {error && (
          <Alert tone="danger">
            <p>{error}</p>
            {problems.length > 0 && (
              <ul className="list-disc space-y-1 pl-5 pt-2 text-sm">
                {problems.slice(0, 20).map((p, i) => (
                  <li key={i} className="break-words">
                    {p.path && <span className="break-all font-mono">{p.path}: </span>}
                    {p.message}
                  </li>
                ))}
              </ul>
            )}
          </Alert>
        )}
      </div>
    </Dialog>
  );
}

function ApiSpecsView() {
  const router = useRouter();
  const { page, setPage } = useQueryState();
  const specs = useApi<Page<ApiSpec>>(`/v1/api-specs?limit=${PAGE_SIZE}&offset=${(page - 1) * PAGE_SIZE}`);
  const [uploading, setUploading] = useState(false);
  const upload = (
    <Button variant="primary" onClick={() => setUploading(true)}>
      <Upload aria-hidden="true" className="h-4 w-4" />
      Upload
    </Button>
  );

  return (
    <>
      <PageHeader
        title="API descriptions"
        description="OpenAPI documents that tests are made from. The newest version of each is listed."
        actions={
          <>
            <RefreshButton onClick={specs.reload} loading={specs.loading} />
            {upload}
          </>
        }
      />
      <Card>
        <ApiContent state={specs} errorTitle="API descriptions could not be loaded">
          {({ items, total }) =>
            total === 0 ? (
              <EmptyState icon={<FileCode2 className="h-8 w-8" />} title="No API descriptions yet" description="Upload the OpenAPI document of the API you want to test." action={upload} />
            ) : (
              <>
                <Table label="API descriptions">
                  <thead>
                    <tr>
                      <Th>Name</Th>
                      <Th numeric>Version</Th>
                      <Th numeric className="hidden sm:table-cell">
                        Operations
                      </Th>
                      <Th className="hidden md:table-cell">Uploaded</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((s) => (
                      <tr key={s.id} className="hover:bg-canvas">
                        <Td className="w-full min-w-32">
                          <Link href={`/api-specs/${s.id}`} className="break-words font-medium text-accent-hover hover:underline">
                            {s.name}
                          </Link>
                          <p className="break-words text-sm text-ink-secondary">
                            {s.title} {s.api_version}
                          </p>
                        </Td>
                        <Td numeric>{s.version}</Td>
                        <Td numeric className="hidden sm:table-cell">
                          {s.operation_count}
                        </Td>
                        <Td className="hidden whitespace-nowrap text-ink-secondary md:table-cell">{formatDateTime(s.created_at)}</Td>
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
      {uploading && <UploadDialog onClose={() => setUploading(false)} onUploaded={(spec) => router.push(`/api-specs/${spec.id}`)} />}
    </>
  );
}

export default function ApiSpecsPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <ApiSpecsView />
      </Suspense>
    </ConsoleShell>
  );
}
