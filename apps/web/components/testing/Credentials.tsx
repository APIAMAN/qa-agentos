"use client";

import { useState } from "react";
import { KeyRound, Plus } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ApiContent } from "@/components/ui/ApiContent";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { Alert, EmptyState } from "@/components/ui/Feedback";
import { Field, Input, Select } from "@/components/ui/Field";
import { Table, Td, Th } from "@/components/ui/Table";
import { errorMessage, readJson, toApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { CREDENTIAL_KINDS, credentialKindLabel } from "@/lib/targets";
import type { Credential } from "@/lib/types";
import { useApi } from "@/lib/useApi";

/** Values are only ever sent. They live in this dialog until it closes, and the API never returns them. */
function CredentialDialog({ targetId, credential, onClose, onSaved }: { targetId: string; credential?: Credential; onClose: () => void; onSaved: () => void }) {
  const { apiFetch } = useAuth();
  const [name, setName] = useState("");
  const [kind, setKind] = useState(credential?.kind ?? "api_key");
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fields = CREDENTIAL_KINDS[kind]?.fields ?? [];

  const save = async () => {
    setBusy(true);
    setError(null);
    const sent = Object.fromEntries(fields.map((f) => [f.name, values[f.name] ?? ""]));
    try {
      const path = `/v1/targets/${targetId}/credentials`;
      const res = credential
        ? await apiFetch(`${path}/${credential.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values: sent }) })
        : await apiFetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, kind, values: sent }) });
      await readJson<Credential>(res);
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={credential ? `Replace ${credential.name}` : "New credential"}
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" loading={busy} onClick={save}>
            {credential ? "Replace" : "Save credential"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {!credential && (
          <>
            <Field label="Name" hint="Use the name of the login method in the API description, so it is chosen automatically." required>
              {(field) => <Input {...field} value={name} maxLength={128} autoComplete="off" onChange={(e) => setName(e.target.value)} />}
            </Field>
            <Field label="Kind">
              {(field) => (
                <Select
                  {...field}
                  value={kind}
                  onChange={(e) => {
                    setKind(e.target.value);
                    setValues({});
                  }}
                >
                  {Object.entries(CREDENTIAL_KINDS).map(([id, { label }]) => (
                    <option key={id} value={id}>
                      {label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </>
        )}
        {fields.map((secret) => (
          <Field key={secret.name} label={secret.label} required>
            {(field) => (
              <Input
                {...field}
                type={secret.visible ? "text" : "password"}
                autoComplete={secret.visible ? "off" : "new-password"}
                value={values[secret.name] ?? ""}
                onChange={(e) => setValues((prev) => ({ ...prev, [secret.name]: e.target.value }))}
              />
            )}
          </Field>
        ))}
        <p className="text-sm text-ink-secondary">The values are stored encrypted and are never shown again. Use an account made for testing.</p>
        {error && <Alert tone="danger">The credential was not saved. {error}</Alert>}
      </div>
    </Dialog>
  );
}

export function Credentials({ targetId }: { targetId: string }) {
  const { apiFetch } = useAuth();
  const credentials = useApi<{ items: Credential[] }>(`/v1/targets/${targetId}/credentials`);
  const [editing, setEditing] = useState<Credential | "new" | null>(null);
  const [deleting, setDeleting] = useState<Credential | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async () => {
    if (!deleting) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/v1/targets/${targetId}/credentials/${deleting.id}`, { method: "DELETE" });
      if (!res.ok) throw await toApiError(res);
      setDeleting(null);
      void credentials.refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader
        title="Credentials"
        description="Logins that tests on this target may use."
        actions={
          <Button size="sm" onClick={() => setEditing("new")}>
            <Plus aria-hidden="true" className="h-4 w-4" />
            Add credential
          </Button>
        }
      />
      <ApiContent state={credentials} errorTitle="Credentials could not be loaded" rows={2}>
        {({ items }) =>
          items.length === 0 ? (
            <EmptyState heading="h3" icon={<KeyRound className="h-8 w-8" />} title="No credentials" description="Operations that need a login are tested only when there is a credential for them." />
          ) : (
            <Table label="Credentials">
              <thead>
                <tr>
                  <Th>Name</Th>
                  <Th>Kind</Th>
                  <Th className="hidden md:table-cell">Changed</Th>
                  <Th>
                    <span className="sr-only">Actions</span>
                  </Th>
                </tr>
              </thead>
              <tbody>
                {items.map((c) => (
                  <tr key={c.id}>
                    <Td className="break-all font-medium">{c.name}</Td>
                    <Td>{credentialKindLabel(c.kind)}</Td>
                    <Td className="hidden whitespace-nowrap text-ink-secondary md:table-cell">{formatDateTime(c.updated_at)}</Td>
                    <Td>
                      <div className="flex justify-end gap-2">
                        {CREDENTIAL_KINDS[c.kind] && (
                          <Button size="sm" aria-label={`Replace ${c.name}`} onClick={() => setEditing(c)}>
                            Replace
                          </Button>
                        )}
                        <Button
                          size="sm"
                          aria-label={`Delete ${c.name}`}
                          onClick={() => {
                            setError(null);
                            setDeleting(c);
                          }}
                        >
                          Delete
                        </Button>
                      </div>
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )
        }
      </ApiContent>
      {editing && (
        <CredentialDialog
          targetId={targetId}
          credential={editing === "new" ? undefined : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            void credentials.refresh();
          }}
        />
      )}
      <Dialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title={`Delete ${deleting?.name ?? "credential"}?`}
        footer={
          <>
            <Button onClick={() => setDeleting(null)}>Keep it</Button>
            <Button variant="danger" loading={busy} onClick={remove}>
              Delete
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <p>Tests that need this login no longer run. This cannot be undone.</p>
          {error && <Alert tone="danger">The credential was not deleted. {error}</Alert>}
        </div>
      </Dialog>
    </Card>
  );
}
