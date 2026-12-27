"use client";

import { useEffect, useState } from "react";

export type ApiHealth = "checking" | "healthy" | "unreachable";

/** Asks the API's public `/health` endpoint once, when the page opens. */
export function useApiHealth(): { health: ApiHealth } {
  const [health, setHealth] = useState<ApiHealth>("checking");

  useEffect(() => {
    let active = true;
    fetch("/health", { cache: "no-store" })
      .then(async (res) => res.ok && (await res.json())?.status === "healthy")
      .catch(() => false)
      .then((healthy) => {
        if (active) setHealth(healthy ? "healthy" : "unreachable");
      });
    return () => {
      active = false;
    };
  }, []);

  return { health };
}
