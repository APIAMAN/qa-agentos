"use client";

import { Suspense, useMemo, useState } from "react";
import { Bug, Package, Upload } from "lucide-react";
import { ArtifactsTable } from "@/components/artifacts/ArtifactsTable";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ApiContent } from "@/components/ui/ApiContent";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Card, PageHeader } from "@/components/ui/Card";
import { Pagination, RefreshButton, SearchInput } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert, EmptyState } from "@/components/ui/Feedback";
import { Field, Input, Select } from "@/components/ui/Field";
import { errorMessage } from "@/lib/api";
import { ARTIFACT_TYPES, uploadTextArtifact } from "@/lib/artifacts";
import type { Artifact, Page } from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useQueryState } from "@/lib/useQueryState";

const PAGE_SIZE = 20;
const UPLOAD_TYPES = ["log", "text", "json", "markdown"]; // the API accepts text content only

function UploadDialog({ open, onClose, onUploaded }: { open: boolean; onClose: () => void; onUploaded: (artifact: Artifact) => void }) {
  const { apiFetch } = useAuth();
  const [file, setFile] = useState<File | null>(null);
  const [type, setType] = useState("log");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const close = () => {
    setFile(null);
    setError(null);
    onClose();
  };
  const upload = async () => {
    if (!file) {
      setError("Choose a file first.");
      return;
    }
    setUploading(true);
    setError(null);
    try {
      onUploaded(await uploadTextArtifact(apiFetch, file, type));
      close();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setUploading(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title="Upload a file"
      footer={
        <>
          <Button onClick={close}>Close</Button>
          <Button variant="primary" loading={uploading} onClick={upload}>
            {uploading ? "Uploading…" : "Upload"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="File" hint="UTF-8 text, up to 50 MB. The API does not accept binary files yet." required>
          {(field) => <Input {...field} type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="h-auto py-1.5" />}
        </Field>
        <Field label="Type">
          {(field) => (
            <Select {...field} value={type} onChange={(e) => setType(e.target.value)}>
              {UPLOAD_TYPES.map((t) => (
                <option key={t}>{t}</option>
              ))}
            </Select>
          )}
        </Field>
        {error && <Alert tone="danger">{error}</Alert>}
      </div>
    </Dialog>
  );
}

function ArtifactsView() {
  const { params, update, page, setPage } = useQueryState();
  const type = params.get("type") ?? "";
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (type) query.set("type", type);
  const artifacts = useApi<Page<Artifact>>(`/v1/artifacts?${query}`);
  const [search, setSearch] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploaded, setUploaded] = useState<Artifact | null>(null);

  const visible = useMemo(() => {
    const term = search.trim().toLowerCase();
    return (artifacts.data?.items ?? []).filter((a) => [a.name, a.run_id ?? "", a.id].some((text) => text.toLowerCase().includes(term)));
  }, [artifacts.data, search]);

  return (
    <>
      <PageHeader
        title="Artifacts"
        description="Files that were uploaded or created by runs in this project."
        actions={
          <>
            <RefreshButton onClick={artifacts.reload} loading={artifacts.loading} />
            <Button variant="primary" onClick={() => setUploading(true)}>
              <Upload aria-hidden="true" className="h-4 w-4" />
              Upload
            </Button>
          </>
        }
      />
      {uploaded && (
        <Alert
          tone="success"
          action={
            uploaded.artifact_type !== "markdown" && (
              <ButtonLink size="sm" href={`/runs/new?agent=bug-analyzer&log_artifact_id=${uploaded.id}`}>
                <Bug aria-hidden="true" className="h-4 w-4" />
                Analyze
              </ButtonLink>
            )
          }
        >
          <span className="break-words">{uploaded.name} was uploaded.</span>
        </Alert>
      )}
      <Card>
        <div className="flex flex-col gap-3 border-b border-line p-3 sm:flex-row sm:items-center sm:justify-between">
          <Select aria-label="Type" value={type} onChange={(e) => update({ type: e.target.value || null, page: null })} className="sm:w-44">
            <option value="">All types</option>
            {ARTIFACT_TYPES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </Select>
          <SearchInput label="Search this page" value={search} onChange={setSearch} />
        </div>
        <ApiContent state={artifacts} errorTitle="Artifacts could not be loaded">
          {({ items, total }) => (
            <>
              {visible.length > 0 ? (
                <ArtifactsTable artifacts={visible} showRun />
              ) : (
                <EmptyState
                  icon={<Package className="h-8 w-8" />}
                  title={items.length > 0 ? "No match on this page" : type ? "No files of this type" : "No files yet"}
                  description={items.length > 0 ? "Search looks through the files on this page only, because the API has no file search." : type ? "Choose another type to see more files." : "Upload a log, or start a run that creates files."}
                />
              )}
              {total > 0 && <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />}
            </>
          )}
        </ApiContent>
      </Card>
      <UploadDialog
        open={uploading}
        onClose={() => setUploading(false)}
        onUploaded={(artifact) => {
          setUploaded(artifact);
          void artifacts.reload();
        }}
      />
    </>
  );
}

export default function ArtifactsPage() {
  return (
    <ConsoleShell>
      <Suspense>
        <ArtifactsView />
      </Suspense>
    </ConsoleShell>
  );
}
