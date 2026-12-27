"use client";

import { useEffect, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { FullPageLoading } from "@/components/ui/Spinner";
import { useAuth } from "./AuthContext";

const PUBLIC_PATHS = ["/login"];

/**
 * Every page except the public ones needs a session, so new pages are protected by default. Pages are
 * not mounted, and send no requests, until the session is confirmed. This is for the user's benefit:
 * the API itself checks the token on every request.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const { status, endReason } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const isPublic = PUBLIC_PATHS.includes(pathname);

  useEffect(() => {
    if (isPublic || status !== "unauthenticated") return;
    const params = new URLSearchParams();
    if (endReason === "expired") params.set("reason", "expired");
    // After a deliberate sign-out the next person starts at the dashboard, not on this page.
    const here = window.location.pathname + window.location.search;
    if (endReason !== "signed_out" && here !== "/") params.set("next", here);
    const query = params.toString();
    router.replace(query ? `/login?${query}` : "/login");
  }, [isPublic, status, endReason, router]);

  if (isPublic || status === "authenticated") return <>{children}</>;
  return <FullPageLoading label={status === "loading" ? "Checking your session…" : "Redirecting to sign in…"} />;
}
