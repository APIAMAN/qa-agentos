"use client";

import { useEffect } from "react";
import { ButtonLink } from "@/components/ui/Button";
import { ErrorState } from "@/components/ui/Feedback";

export default function ErrorPage({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <main className="flex min-h-screen items-center justify-center">
      <ErrorState
        heading="h1"
        title="This page could not be shown"
        description={error.digest ? `Error reference: ${error.digest}` : "Try again. If it keeps happening, check the browser console for details."}
        onRetry={reset}
        action={<ButtonLink href="/">Go to dashboard</ButtonLink>}
      />
    </main>
  );
}
