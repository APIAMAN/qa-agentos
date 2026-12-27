/** Milliseconds until the token's `exp`, or null when it cannot be read. Only used to decide when to ask the API. */
export function msUntilExpiry(token: string, now: number = Date.now()): number | null {
  try {
    const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    return typeof payload.exp === "number" ? payload.exp * 1000 - now : null;
  } catch {
    return null;
  }
}

/** The page to open after sign-in. Anything that is not a path on this site becomes "/". */
export function safeNextPath(next: string | null, origin: string): string {
  if (!next || !next.startsWith("/")) return "/";
  try {
    const url = new URL(next, origin);
    if (url.origin !== origin || url.pathname === "/login") return "/";
    return url.pathname + url.search + url.hash;
  } catch {
    return "/";
  }
}
