"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { readJson } from "@/lib/api";
import { msUntilExpiry } from "@/lib/session";
import type { Project, User } from "@/lib/types";

export type { Project } from "@/lib/types";

/** `loading` covers reading the saved token and asking the API whether it is still valid. */
export type SessionStatus = "loading" | "authenticated" | "unauthenticated";
export type SessionEndReason = "signed_out" | "expired";

interface AuthContextType {
  token: string | null;
  status: SessionStatus;
  isAuthenticated: boolean;
  /** Why the last session ended; null when there was none in this tab. */
  endReason: SessionEndReason | null;
  user: User | null;
  login: (email: string, password: string) => Promise<string>;
  logout: () => void;
  /** `fetch` with the token and project headers. A 401 ends the session. */
  apiFetch: (input: string, init?: RequestInit) => Promise<Response>;
  projects: Project[];
  selectedProject: Project | null;
  setSelectedProject: (p: Project | null) => void;
  fetchProjects: () => Promise<Project[]>;
  /** The last project request failed, so an empty `projects` does not mean there are none. */
  projectsFailed: boolean;
}

const AuthContext = createContext<AuthContextType | null>(null);

const TOKEN_KEY = "qa_agentos_token";
const PROJECT_KEY = "qa_agentos_project_id";
const MAX_TIMEOUT_MS = 2 ** 31 - 1; // longer delays make setTimeout fire immediately

/** localStorage can be blocked by the browser; the session then lasts until the tab is closed. */
const storage = {
  get(key: string): string | null {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  },
  set(key: string, value: string | null) {
    try {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    } catch {
      // Ignore
    }
  },
};

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const [status, setStatus] = useState<SessionStatus>("loading");
  const [endReason, setEndReason] = useState<SessionEndReason | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsFailed, setProjectsFailed] = useState(false);
  const [selectedProject, setSelectedProjectState] = useState<Project | null>(null);
  // The token in use right now, so a late 401 for an old token cannot end a newer session.
  const currentToken = useRef<string | null>(null);

  const startSession = useCallback((newToken: string) => {
    currentToken.current = newToken;
    setStatus("loading");
    setEndReason(null);
    setToken(newToken);
  }, []);

  const endSession = useCallback((reason: SessionEndReason | null) => {
    currentToken.current = null;
    setToken(null);
    setUser(null);
    setProjects([]);
    setSelectedProjectState(null);
    setEndReason(reason);
    setStatus("unauthenticated");
  }, []);

  const expireSession = useCallback(
    (expiredToken: string) => {
      if (currentToken.current !== expiredToken) return;
      storage.set(TOKEN_KEY, null); // the project choice is kept for when they sign back in
      endSession("expired");
    },
    [endSession]
  );

  const logout = useCallback(() => {
    storage.set(TOKEN_KEY, null);
    storage.set(PROJECT_KEY, null);
    endSession("signed_out");
  }, [endSession]);

  // Restore the saved session, and follow sign-in and sign-out in other tabs.
  useEffect(() => {
    const saved = storage.get(TOKEN_KEY);
    if (saved) startSession(saved);
    else setStatus("unauthenticated");

    const onStorage = (e: StorageEvent) => {
      if (e.key !== TOKEN_KEY && e.key !== null) return;
      const next = storage.get(TOKEN_KEY);
      if (next === currentToken.current) return;
      if (next) startSession(next);
      else endSession("signed_out");
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [startSession, endSession]);

  const authorizedFetch = useCallback(
    async (authToken: string, input: string, init?: RequestInit): Promise<Response> => {
      const headers = new Headers(init?.headers);
      const usesSession = !headers.has("Authorization");
      if (usesSession) headers.set("Authorization", `Bearer ${authToken}`);
      const res = await fetch(input, { ...init, headers });
      if (res.status === 401 && usesSession) expireSession(authToken);
      return res;
    },
    [expireSession]
  );

  const projectId = selectedProject?.id;
  const apiFetch = useCallback(
    (input: string, init?: RequestInit): Promise<Response> => {
      const headers = new Headers(init?.headers);
      if (projectId && !headers.has("X-Project-Id")) headers.set("X-Project-Id", projectId);
      return token ? authorizedFetch(token, input, { ...init, headers }) : fetch(input, { ...init, headers });
    },
    [token, projectId, authorizedFetch]
  );

  const fetchProjects = useCallback(async (): Promise<Project[]> => {
    if (!token) return [];
    try {
      const data = await readJson<Project[]>(await authorizedFetch(token, "/v1/projects"));
      if (currentToken.current !== token) return [];
      setProjects(data);
      setProjectsFailed(false);
      const saved = storage.get(PROJECT_KEY);
      const selected = data.find((p) => p.id === saved) ?? data[0] ?? null;
      setSelectedProjectState(selected);
      if (selected) storage.set(PROJECT_KEY, selected.id);
      return data;
    } catch (err) {
      console.error("Failed to fetch projects", err);
      setProjectsFailed(true);
      return [];
    }
  }, [token, authorizedFetch]);

  // Check the token with the API before any page is shown. If the API is down the session is kept:
  // only a 401 means the token is no longer valid.
  useEffect(() => {
    if (!token) return;
    let active = true;
    const loadUser = async () => {
      try {
        const me = await readJson<User>(await authorizedFetch(token, "/v1/auth/me"));
        if (active) setUser(me);
      } catch (err) {
        console.error("Failed to load the signed-in user", err);
      }
    };
    Promise.all([loadUser(), fetchProjects()]).then(() => {
      if (active && currentToken.current === token) setStatus("authenticated");
    });

    // At the token's expiry time, ask the API again; its answer decides, not this computer's clock.
    const remaining = msUntilExpiry(token);
    const timer =
      remaining !== null && remaining > 0
        ? setTimeout(() => void authorizedFetch(token, "/v1/auth/me").catch(() => {}), Math.min(remaining + 1000, MAX_TIMEOUT_MS))
        : undefined;
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [token, authorizedFetch, fetchProjects]);

  const setSelectedProject = useCallback((p: Project | null) => {
    setSelectedProjectState(p);
    storage.set(PROJECT_KEY, p?.id ?? null);
  }, []);

  const login = useCallback(
    async (email: string, password: string): Promise<string> => {
      const res = await fetch("/v1/auth/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      const { access_token: accessToken } = await readJson<{ access_token: string }>(res);
      storage.set(TOKEN_KEY, accessToken);
      startSession(accessToken);
      return accessToken;
    },
    [startSession]
  );

  const value = useMemo<AuthContextType>(
    () => ({
      token,
      status,
      isAuthenticated: status === "authenticated",
      endReason,
      user,
      login,
      logout,
      apiFetch,
      projects,
      selectedProject,
      setSelectedProject,
      fetchProjects,
      projectsFailed,
    }),
    [token, status, endReason, user, login, logout, apiFetch, projects, selectedProject, setSelectedProject, fetchProjects, projectsFailed]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextType {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside AuthProvider");
  return context;
}
