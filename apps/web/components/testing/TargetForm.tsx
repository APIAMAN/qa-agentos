"use client";

import { useState } from "react";
import { useAuth } from "@/components/auth/AuthContext";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Alert } from "@/components/ui/Feedback";
import { Field, Input, Textarea } from "@/components/ui/Field";
import { ApiError, errorMessage, readJson } from "@/lib/api";
import { METHODS, SAFE_METHODS } from "@/lib/targets";
import type { Target } from "@/lib/types";

/** Create a target, or change `target`. Mount it only while it is open, so it always starts fresh. */
export function TargetFormDialog({ target, onClose, onSaved }: { target?: Target; onClose: () => void; onSaved: (target: Target) => void }) {
  const { apiFetch } = useAuth();
  const [name, setName] = useState(target?.name ?? "");
  const [environment, setEnvironment] = useState(target?.environment ?? "staging");
  const [description, setDescription] = useState(target?.description ?? "");
  const [origins, setOrigins] = useState(target?.allowed_origins.join("\n") ?? "");
  const [methods, setMethods] = useState<string[]>(target?.allowed_methods ?? [...SAFE_METHODS]);
  const [changes, setChanges] = useState(target?.allow_state_changes ?? false);
  const [privateNetwork, setPrivateNetwork] = useState(target?.allow_private_network ?? false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    const body = {
      name,
      environment,
      description: description.trim() || null,
      allowed_origins: origins.split(/\s+/).filter(Boolean),
      allowed_methods: METHODS.filter((m) => methods.includes(m) && (changes || SAFE_METHODS.includes(m))),
      allow_state_changes: changes,
      allow_private_network: privateNetwork,
    };
    try {
      const res = await apiFetch(target ? `/v1/targets/${target.id}` : "/v1/targets", {
        method: target ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      onSaved(await readJson<Target>(res));
    } catch (err) {
      const details = err instanceof ApiError && Array.isArray(err.details) ? err.details.map((d: { message?: string }) => d.message).filter(Boolean) : [];
      setError([errorMessage(err), ...details].join(" "));
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={target ? "Change target" : "New target"}
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" loading={busy} onClick={save}>
            {target ? "Save changes" : "Create target"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Name" required>
            {(field) => <Input {...field} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
          </Field>
          <Field label="Environment" required>
            {(field) => <Input {...field} value={environment} maxLength={50} onChange={(e) => setEnvironment(e.target.value)} />}
          </Field>
        </div>
        <Field label="Description">{(field) => <Input {...field} value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />}</Field>
        <Field label="Addresses" hint="One per line, for example https://staging.example.com. Tests can reach nothing else." required>
          {(field) => <Textarea {...field} rows={3} value={origins} onChange={(e) => setOrigins(e.target.value)} className="font-mono text-sm" />}
        </Field>
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1 h-4 w-4 accent-accent" checked={changes} onChange={(e) => setChanges(e.target.checked)} />
          <span>
            <span className="font-medium">Tests may change data</span>
            <span className="block text-sm text-ink-secondary">Every test plan then needs an approval before it starts. Use a test environment, never production.</span>
          </span>
        </label>
        <fieldset>
          <legend className="pb-1.5 text-sm font-medium">Methods</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            {METHODS.map((method) => {
              const allowed = changes || SAFE_METHODS.includes(method);
              return (
                <label key={method} className={`flex items-center gap-1.5 font-mono text-sm ${allowed ? "" : "text-ink-muted"}`}>
                  <input
                    type="checkbox"
                    className="accent-accent"
                    disabled={!allowed}
                    checked={allowed && methods.includes(method)}
                    onChange={(e) => setMethods(e.target.checked ? [...methods, method] : methods.filter((m) => m !== method))}
                  />
                  {method}
                </label>
              );
            })}
          </div>
        </fieldset>
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1 h-4 w-4 accent-accent" checked={privateNetwork} onChange={(e) => setPrivateNetwork(e.target.checked)} />
          <span>
            <span className="font-medium">On a private network</span>
            <span className="block text-sm text-ink-secondary">For addresses such as localhost. The server must allow it too (ALLOW_PRIVATE_TARGETS).</span>
          </span>
        </label>
        {error && <Alert tone="danger">The target was not saved. {error}</Alert>}
      </div>
    </Dialog>
  );
}
