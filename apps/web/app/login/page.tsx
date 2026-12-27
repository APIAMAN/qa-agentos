"use client";

import { Suspense, useEffect, useState, type FormEvent } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Bot } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Alert } from "@/components/ui/Feedback";
import { Field, Input } from "@/components/ui/Field";
import { FullPageLoading } from "@/components/ui/Spinner";
import { errorMessage } from "@/lib/api";
import { safeNextPath } from "@/lib/session";

function LoginForm() {
  const { status, login } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const next = searchParams.get("next");

  useEffect(() => {
    if (status === "authenticated") router.replace(safeNextPath(next, window.location.origin));
  }, [status, next, router]);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(email, password);
    } catch (err) {
      setError(errorMessage(err));
      setPassword("");
    } finally {
      setSubmitting(false);
    }
  };

  if (status !== "unauthenticated") return <FullPageLoading label={status === "loading" ? "Checking your session…" : "Opening the console…"} />;

  return (
    <main className="flex min-h-screen items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm space-y-6">
        <div className="flex flex-col items-center text-center">
          <div aria-hidden="true" className="mb-4 rounded-lg bg-accent p-2 text-white">
            <Bot className="h-6 w-6" />
          </div>
          <h1 className="text-2xl font-semibold tracking-tight">Sign in to QA AgentOS</h1>
          <p className="mt-1 text-ink-secondary">Use the account your administrator gave you.</p>
        </div>

        {searchParams.get("reason") === "expired" && !error && (
          <Alert tone="info">Your session has expired. Sign in again to continue where you left off.</Alert>
        )}
        {error && <Alert tone="danger">{error}</Alert>}

        <Card className="p-6">
          {/* method="post" keeps the password out of the address bar if the form is sent before the page is ready. */}
          <form method="post" onSubmit={handleSubmit} className="space-y-4">
            <Field label="Email" required>
              {(field) => (
                <Input {...field} type="email" name="email" autoComplete="username" autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
              )}
            </Field>
            <Field label="Password" required>
              {(field) => (
                <Input {...field} type="password" name="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
              )}
            </Field>
            <Button type="submit" variant="primary" loading={submitting} className="w-full">
              {submitting ? "Signing in…" : "Sign in"}
            </Button>
          </form>
        </Card>
      </div>
    </main>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={<FullPageLoading />}>
      <LoginForm />
    </Suspense>
  );
}
