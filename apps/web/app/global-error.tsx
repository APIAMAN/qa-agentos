"use client";

import "./globals.css";
import { useEffect } from "react";
import { ErrorState } from "@/components/ui/Feedback";

/** Replaces the whole document when the root layout itself fails. */
export default function GlobalError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <html lang="en">
      <body>
        <main className="flex min-h-screen items-center justify-center">
          <ErrorState heading="h1" title="QA AgentOS could not start" description="Reload the page or try again." onRetry={reset} />
        </main>
      </body>
    </html>
  );
}
