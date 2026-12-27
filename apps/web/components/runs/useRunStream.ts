"use client";

import { useEffect, useRef, useState } from "react";
import { useAuth } from "@/components/auth/AuthContext";
import { readJson } from "@/lib/api";

export type StreamStatus = "connecting" | "connected" | "reconnecting" | "closed";

const EVENT_NAMES = [
  "run.queued",
  "run.preparing",
  "run.running",
  "run.waiting_for_approval",
  "run.succeeded",
  "run.failed",
  "run.cancelled",
  "run.interrupted",
  "step.started",
  "step.completed",
  "step.failed",
  "approval.created",
  "approval.approved",
  "approval.rejected",
  "artifact.created",
];
const RETRY_MS = 3000;

/**
 * Live events of one run, while `active`. An event says that something changed: the API saves state
 * before it publishes, so `onChange` reloads it. It is also called when the connection drops, because
 * events sent in between are lost.
 */
export function useRunStream(runId: string, active: boolean, onChange: () => void): StreamStatus {
  const { apiFetch } = useAuth();
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const onChangeRef = useRef(onChange);
  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  useEffect(() => {
    if (!active) {
      setStatus("closed");
      return;
    }
    let stopped = false;
    let source: EventSource | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let changeTimer: ReturnType<typeof setTimeout> | undefined;

    // Several events often arrive together; one reload covers them all.
    const changed = () => {
      clearTimeout(changeTimer);
      changeTimer = setTimeout(() => onChangeRef.current(), 150);
    };
    const retry = () => {
      if (stopped) return;
      source?.close();
      setStatus("reconnecting");
      changed();
      retryTimer = setTimeout(connect, RETRY_MS);
    };
    const connect = async () => {
      try {
        // EventSource cannot send headers, so each connection uses its own single-use ticket.
        const { ticket } = await readJson<{ ticket: string }>(await apiFetch(`/v1/runs/${runId}/events/ticket`, { method: "POST" }));
        if (stopped) return;
        source = new EventSource(`/v1/runs/${runId}/events?ticket=${encodeURIComponent(ticket)}`);
        source.onopen = () => setStatus("connected");
        source.onerror = retry;
        EVENT_NAMES.forEach((name) => source?.addEventListener(name, changed));
      } catch {
        retry();
      }
    };

    setStatus("connecting");
    void connect();
    return () => {
      stopped = true;
      source?.close();
      clearTimeout(retryTimer);
      clearTimeout(changeTimer);
    };
  }, [runId, active, apiFetch]);

  return status;
}
