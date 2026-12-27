"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "@/components/auth/AuthContext";
import { errorMessage, readJson } from "./api";

export interface ApiState<T> {
  data: T | null;
  /** Set when the last request failed; `data` then still holds the previous answer, if any. */
  error: string | null;
  loading: boolean;
  reload: () => Promise<void>;
  /** Like `reload`, without the loading state: for live updates. */
  refresh: () => Promise<void>;
}

/**
 * GETs `path` for the current project, again when either changes. `null` means nothing to load yet.
 * With `pollMs` it also refreshes quietly while the tab is visible.
 */
export function useApi<T>(path: string | null, pollMs?: number): ApiState<T> {
  const { apiFetch } = useAuth();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const latest = useRef(0); // only the newest request may update the state

  const load = useCallback(
    async (quiet: boolean) => {
      if (path === null) return;
      const request = ++latest.current;
      if (!quiet) setLoading(true);
      try {
        const body = await readJson<T>(await apiFetch(path));
        if (request !== latest.current) return;
        setData(body);
        setError(null);
      } catch (err) {
        if (request === latest.current) setError(errorMessage(err));
      } finally {
        if (request === latest.current) setLoading(false);
      }
    },
    [path, apiFetch]
  );

  useEffect(() => {
    setData(null);
    setError(null);
    void load(false);
    return () => {
      latest.current += 1;
    };
  }, [load]);

  useEffect(() => {
    if (!pollMs) return;
    const timer = setInterval(() => {
      if (!document.hidden) void load(true);
    }, pollMs);
    return () => clearInterval(timer);
  }, [load, pollMs]);

  const reload = useCallback(() => load(false), [load]);
  const refresh = useCallback(() => load(true), [load]);
  return { data, error, loading: path !== null && loading, reload, refresh };
}
