"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Download, Eye } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { Badge } from "@/components/ui/Badge";
import { Button, IconButton } from "@/components/ui/Button";
import { CodeBlock, CopyButton } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert, Skeleton } from "@/components/ui/Feedback";
import { Table, Td, Th } from "@/components/ui/Table";
import { errorMessage } from "@/lib/api";
import { fetchArtifact, useArtifactDownload } from "@/lib/artifacts";
import { formatBytes, formatDateTime, shortId } from "@/lib/format";
import type { Artifact } from "@/lib/types";

const TEXT_TYPES = ["log", "text", "json", "report", "markdown"];
const MAX_PREVIEW_BYTES = 1024 * 1024;

function noPreviewReason(artifact: Artifact): string | null {
  if (!TEXT_TYPES.includes(artifact.artifact_type)) return `Files of type ${artifact.artifact_type} have no preview. Download the file to open it.`;
  if (artifact.file_size_bytes > MAX_PREVIEW_BYTES) return `This file is ${formatBytes(artifact.file_size_bytes)}, which is too large to preview. Download it to open it.`;
  return null;
}

function Preview({ artifact }: { artifact: Artifact }) {
  const { apiFetch } = useAuth();
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reason = noPreviewReason(artifact);

  useEffect(() => {
    if (reason) return;
    let active = true;
    fetchArtifact(apiFetch, artifact.id)
      .then((blob) => blob.text())
      .then((content) => {
        if (active) setText(content);
      })
      .catch((err) => {
        if (active) setError(errorMessage(err));
      });
    return () => {
      active = false;
    };
  }, [apiFetch, artifact.id, reason]);

  if (reason) return <Alert>{reason}</Alert>;
  if (error) return <Alert tone="danger">The preview could not be loaded. {error}</Alert>;
  if (text === null) return <Skeleton className="h-64" />;
  // Shown as text, never as a page: stored HTML could contain scripts.
  return <CodeBlock label="Content" value={text} />;
}

/** Stored files with preview and download. `showRun` adds the run that produced each file. */
export function ArtifactsTable({ artifacts, showRun = false }: { artifacts: Artifact[]; showRun?: boolean }) {
  const { download, downloadingId, downloadError } = useArtifactDownload();
  const [preview, setPreview] = useState<Artifact | null>(null);

  return (
    <>
      {downloadError && (
        <div className="p-4">
          <Alert tone="danger">{downloadError}</Alert>
        </div>
      )}
      <Table label="Artifacts">
        <thead>
          <tr>
            <Th>Name</Th>
            <Th className="hidden sm:table-cell">Type</Th>
            {showRun && <Th className="hidden md:table-cell">Run</Th>}
            <Th numeric className="hidden sm:table-cell">
              Size
            </Th>
            <Th className="hidden lg:table-cell">Created</Th>
            <Th className="hidden xl:table-cell">SHA-256</Th>
            <Th>
              <span className="sr-only">Actions</span>
            </Th>
          </tr>
        </thead>
        <tbody>
          {artifacts.map((a) => (
            <tr key={a.id} className="hover:bg-canvas">
              <Td className="w-full min-w-32 max-w-0">
                <p className="truncate font-medium" title={a.name}>
                  {a.name}
                </p>
                <p className="text-sm text-ink-secondary sm:hidden">
                  {a.artifact_type} · {formatBytes(a.file_size_bytes)}
                </p>
              </Td>
              <Td className="hidden sm:table-cell">
                <span className="flex gap-1">
                  <Badge>{a.artifact_type}</Badge>
                  {a.sensitive && <Badge tone="warning">Sensitive</Badge>}
                </span>
              </Td>
              {showRun && (
                <Td className="hidden md:table-cell">
                  {a.run_id ? (
                    <Link href={`/runs/${a.run_id}`} className="font-mono text-sm text-accent-hover hover:underline">
                      {shortId(a.run_id)}
                    </Link>
                  ) : (
                    <span className="whitespace-nowrap text-ink-secondary">Uploaded</span>
                  )}
                </Td>
              )}
              <Td numeric className="hidden whitespace-nowrap sm:table-cell">
                {formatBytes(a.file_size_bytes)}
              </Td>
              <Td className="hidden whitespace-nowrap text-ink-secondary lg:table-cell">{formatDateTime(a.created_at)}</Td>
              <Td className="hidden xl:table-cell">
                <span className="flex items-center font-mono text-sm text-ink-secondary">
                  {a.content_hash.slice(0, 12)}
                  <CopyButton value={a.content_hash} label={`Copy SHA-256 of ${a.name}`} />
                </span>
              </Td>
              <Td>
                <div className="flex justify-end">
                  <IconButton label={`Preview ${a.name}`} onClick={() => setPreview(a)}>
                    <Eye className="h-4 w-4" />
                  </IconButton>
                  <IconButton label={`Download ${a.name}`} disabled={downloadingId === a.id} onClick={() => download(a.id, a.name)}>
                    <Download className="h-4 w-4" />
                  </IconButton>
                </div>
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <Dialog
        open={preview !== null}
        onClose={() => setPreview(null)}
        title={preview?.name ?? "Preview"}
        layout="wide"
        footer={
          preview && (
            <Button loading={downloadingId === preview.id} onClick={() => download(preview.id, preview.name)}>
              <Download aria-hidden="true" className="h-4 w-4" />
              Download
            </Button>
          )
        }
      >
        {preview?.sensitive && (
          <div className="pb-4">
            <Alert tone="warning">This file holds recorded requests and responses. Passwords and tokens are removed, but it may contain customer data.</Alert>
          </div>
        )}
        {preview && <Preview artifact={preview} />}
      </Dialog>
    </>
  );
}
