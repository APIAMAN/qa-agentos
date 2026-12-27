"use client";

import { useCallback } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

/** Filters and page numbers kept in the address, so reload, Back and shared links keep them. */
export function useQueryState() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();

  const update = useCallback(
    (changes: Record<string, string | null>) => {
      const next = new URLSearchParams(params.toString());
      for (const [key, value] of Object.entries(changes)) {
        if (value) next.set(key, value);
        else next.delete(key);
      }
      const query = next.toString();
      router.push(query ? `${pathname}?${query}` : pathname, { scroll: false });
    },
    [params, pathname, router]
  );

  const page = Math.max(1, Math.floor(Number(params.get("page"))) || 1);
  const setPage = useCallback((n: number) => update({ page: n > 1 ? String(n) : null }), [update]);
  return { params, update, page, setPage };
}
