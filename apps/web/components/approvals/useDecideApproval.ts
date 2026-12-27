"use client";

import { useCallback, useState } from "react";
import { useAuth } from "@/components/auth/AuthContext";
import { errorMessage, readJson } from "@/lib/api";
import type { Approval } from "@/lib/types";

export type Decision = "approve" | "reject";

export function useDecideApproval() {
  const { apiFetch } = useAuth();
  const [deciding, setDeciding] = useState<Decision | null>(null);
  const [error, setError] = useState<string | null>(null);

  /** Resolves to true once the API has saved the decision. */
  const decide = useCallback(
    async (approvalId: string, decision: Decision, note: string): Promise<boolean> => {
      setDeciding(decision);
      setError(null);
      try {
        const res = await apiFetch(`/v1/approvals/${approvalId}/${decision}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ decision_note: note.trim() || null }),
        });
        await readJson<Approval>(res);
        return true;
      } catch (err) {
        setError(errorMessage(err));
        return false;
      } finally {
        setDeciding(null);
      }
    },
    [apiFetch]
  );

  const clearError = useCallback(() => setError(null), []);
  return { decide, deciding, error, clearError };
}
