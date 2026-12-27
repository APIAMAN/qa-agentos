"use client";

import { useCallback, useState } from "react";
import { useAuth } from "@/components/auth/AuthContext";
import { errorMessage, readJson, toApiError } from "./api";
import type { Artifact } from "./types";

type ApiFetch = (input: string, init?: RequestInit) => Promise<Response>;

/** Types the API accepts (modules/artifacts/service.py). */
export const ARTIFACT_TYPES = ["log", "text", "json", "report", "markdown", "trace", "screenshot", "video", "binary"] as const;
export const MAX_ARTIFACT_BYTES = 50 * 1024 * 1024;
/** `log.parse` reads this much of a log and ignores the rest. */
export const MAX_ANALYZED_LOG_BYTES = 2 * 1024 * 1024;

/** The token travels in a header, so a plain link to the API is refused; the file is fetched instead. */
export async function fetchArtifact(apiFetch: ApiFetch, id: string): Promise<Blob> {
  const res = await apiFetch(`/v1/artifacts/${id}/download`);
  if (!res.ok) throw await toApiError(res);
  return res.blob();
}

export function useArtifactDownload() {
  const { apiFetch } = useAuth();
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const download = useCallback(
    async (id: string, filename: string) => {
      setDownloadingId(id);
      setDownloadError(null);
      try {
        const url = URL.createObjectURL(await fetchArtifact(apiFetch, id));
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 60_000); // some browsers read it after click() returns
      } catch (err) {
        setDownloadError(`${filename} could not be downloaded. ${errorMessage(err)}`);
      } finally {
        setDownloadingId(null);
      }
    },
    [apiFetch]
  );

  return { download, downloadingId, downloadError };
}

/** Uploads a text file. The API takes text content only, so files with binary data are refused here. */
export async function uploadTextArtifact(apiFetch: ApiFetch, file: File, artifactType: string): Promise<Artifact> {
  if (file.size === 0) throw new Error("This file is empty.");
  if (file.size > MAX_ARTIFACT_BYTES) throw new Error("This file is larger than the 50 MB limit.");
  let content: string;
  try {
    content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new Error("Only UTF-8 text files can be uploaded.");
  }
  if (content.includes("\0")) throw new Error("Only text files can be uploaded. This one contains binary data.");
  const res = await apiFetch("/v1/artifacts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: file.name, artifact_type: artifactType, content, content_type: artifactType === "json" ? "application/json" : "text/plain" }),
  });
  return readJson<Artifact>(res);
}
