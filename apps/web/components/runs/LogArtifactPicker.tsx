"use client";

import { useRef, useState, type ComponentProps } from "react";
import { Upload } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Feedback";
import { Select } from "@/components/ui/Field";
import { errorMessage } from "@/lib/api";
import { MAX_ANALYZED_LOG_BYTES, uploadTextArtifact } from "@/lib/artifacts";
import { formatBytes, formatDateTime, shortId } from "@/lib/format";
import type { Artifact, Page } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const TYPES = ["log", "text", "json"]; // what the Bug Analyzer can read

/** Upload a log, or choose one that is already stored in this project. */
export function LogArtifactPicker({ value, onChange, field }: { value: string; onChange: (id: string) => void; field: Omit<ComponentProps<typeof Select>, "value" | "onChange"> }) {
  const { apiFetch } = useAuth();
  const log = useApi<Page<Artifact>>("/v1/artifacts?type=log&limit=100");
  const text = useApi<Page<Artifact>>("/v1/artifacts?type=text&limit=100");
  const json = useApi<Page<Artifact>>("/v1/artifacts?type=json&limit=100");
  const [uploaded, setUploaded] = useState<Artifact[]>([]);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const stored = [log, text, json].flatMap((s) => s.data?.items ?? []).filter((a) => !a.sensitive && !uploaded.some((u) => u.id === a.id));
  const options = [...uploaded, ...stored].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const selected = options.find((a) => a.id === value);
  const incomplete = [log, text, json].some((s) => s.data && s.data.total > s.data.items.length);
  const listError = log.error ?? text.error ?? json.error;

  const upload = async (file: File) => {
    setUploading(true);
    setError(null);
    try {
      const artifact = await uploadTextArtifact(apiFetch, file, "log");
      setUploaded((prev) => [artifact, ...prev]);
      onChange(artifact.id);
    } catch (err) {
      setError(`${file.name} was not uploaded. ${errorMessage(err)}`);
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-col gap-2 sm:flex-row">
        <Select {...field} value={value} onChange={(e) => onChange(e.target.value)} className="min-w-0 flex-1">
          <option value="">{log.loading || text.loading || json.loading ? "Loading stored logs…" : options.length ? "Choose a stored file" : "No stored files yet"}</option>
          {value && !selected && <option value={value}>Artifact {shortId(value)}</option>}
          {options.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name} · {a.artifact_type} · {formatDateTime(a.created_at)}
            </option>
          ))}
        </Select>
        <input
          ref={fileRef}
          type="file"
          hidden
          aria-label="Log file"
          accept=".log,.txt,.json,.jsonl,.ndjson,.out,.err,text/*,application/json"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = ""; // choosing the same file again must fire a change
            if (file) void upload(file);
          }}
        />
        <Button loading={uploading} onClick={() => fileRef.current?.click()}>
          {!uploading && <Upload aria-hidden="true" className="h-4 w-4" />}
          {uploading ? "Uploading…" : "Upload a log"}
        </Button>
      </div>
      <p className="text-sm text-ink-secondary">Upload UTF-8 text, up to 50 MB, or choose a stored {TYPES.join(", ")} file.</p>
      {incomplete && <p className="text-sm text-ink-secondary">Only the newest 100 files of each type are listed.</p>}
      {error && <Alert tone="danger">{error}</Alert>}
      {listError && <Alert tone="warning">Stored files could not be listed. {listError}</Alert>}
      {selected && selected.file_size_bytes > MAX_ANALYZED_LOG_BYTES && (
        <Alert tone="warning">
          This file is {formatBytes(selected.file_size_bytes)}. The analyzer reads only the first {formatBytes(MAX_ANALYZED_LOG_BYTES)}, so upload the part that contains the failure.
        </Alert>
      )}
    </div>
  );
}
