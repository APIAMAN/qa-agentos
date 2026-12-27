"use client";

import { useState, type FormEvent } from "react";
import { Plus } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { ConsoleShell } from "@/components/layout/ConsoleShell";
import { ApiContent } from "@/components/ui/ApiContent";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader, PageHeader } from "@/components/ui/Card";
import { DetailList } from "@/components/ui/Data";
import { Dialog } from "@/components/ui/Dialog";
import { Alert, EmptyState, ErrorState } from "@/components/ui/Feedback";
import { Field, Input, Textarea } from "@/components/ui/Field";
import { errorMessage, readJson } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { msUntilExpiry } from "@/lib/session";
import type { Project } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const slugify = (text: string) =>
  text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");

function NewProjectDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (project: Project) => void }) {
  const { apiFetch, projects } = useAuth();
  const [name, setName] = useState("");
  const [slug, setSlug] = useState<string | null>(null); // null follows the name
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [checked, setChecked] = useState(false);

  const finalSlug = slug ?? slugify(name);
  const nameError = name.trim() ? null : "Enter a name.";
  const slugError = !finalSlug
    ? "Enter an ID."
    : finalSlug !== slugify(finalSlug)
      ? "Use lowercase letters, numbers and single hyphens."
      : projects.some((p) => p.slug === finalSlug)
        ? "Another project already uses this ID."
        : null;

  const close = () => {
    setName("");
    setSlug(null);
    setDescription("");
    setError(null);
    setChecked(false);
    onClose();
  };
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setChecked(true);
    if (nameError || slugError) return;
    setSaving(true);
    setError(null);
    try {
      const res = await apiFetch("/v1/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), slug: finalSlug, description: description.trim() || null }),
      });
      onCreated(await readJson<Project>(res));
      close();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title="New project"
      footer={
        <>
          <Button onClick={close}>Close</Button>
          <Button type="submit" form="new-project" variant="primary" loading={saving}>
            Create project
          </Button>
        </>
      }
    >
      <form id="new-project" noValidate onSubmit={submit} className="space-y-4">
        <Field label="Name" required error={checked ? nameError : null}>
          {(field) => <Input {...field} maxLength={255} value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label="Project ID" required hint="A short unique name. It cannot be changed here later." error={checked ? slugError : null}>
          {(field) => <Input {...field} maxLength={255} value={finalSlug} onChange={(e) => setSlug(e.target.value)} className="font-mono" />}
        </Field>
        <Field label="Description">{(field) => <Textarea {...field} value={description} onChange={(e) => setDescription(e.target.value)} />}</Field>
        {error && <Alert tone="danger">The project was not created. {error}</Alert>}
      </form>
    </Dialog>
  );
}

export default function SettingsPage() {
  const { token, user, projects, projectsFailed, fetchProjects, selectedProject, setSelectedProject } = useAuth();
  const health = useApi<{ status: string; environment?: string; dispatcher?: string }>("/health");
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const remaining = token ? msUntilExpiry(token) : null;

  return (
    <ConsoleShell>
      <PageHeader title="Settings" description="Your account, projects and system status." />

      <Card>
        <CardHeader title="Account" />
        <div className="space-y-4 p-4">
          <DetailList
            items={[
              ["Name", user?.full_name],
              ["Email", user?.email],
              ["Role", user && <span className="capitalize">{user.role}</span>],
              ["Signed in until", remaining !== null ? formatDateTime(new Date(Date.now() + remaining).toISOString()) : null],
            ]}
          />
          <p className="text-sm text-ink-secondary">The API cannot change your name or password yet. Ask an administrator.</p>
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Projects"
          description="Runs, bugs, approvals and artifacts belong to one project."
          actions={
            <Button size="sm" onClick={() => setCreating(true)}>
              <Plus aria-hidden="true" className="h-4 w-4" />
              New project
            </Button>
          }
        />
        {notice && (
          <div className="p-4">
            <Alert tone="success">{notice}</Alert>
          </div>
        )}
        {projectsFailed ? (
          <ErrorState title="Projects could not be loaded" onRetry={fetchProjects} />
        ) : projects.length === 0 ? (
          <EmptyState title="No projects" description="Create a project to start running agents." />
        ) : (
          <ul className="divide-y divide-line">
            {projects.map((project) => (
              <li key={project.id} className="flex min-h-14 items-center justify-between gap-4 px-4 py-3">
                <div className="min-w-0">
                  <p className="truncate font-medium">{project.name}</p>
                  <p className="truncate text-sm text-ink-secondary">{project.description || project.slug}</p>
                </div>
                {project.id === selectedProject?.id ? (
                  <Badge tone="accent">Current</Badge>
                ) : !project.is_active ? (
                  <Badge>Inactive</Badge>
                ) : (
                  <Button size="sm" onClick={() => setSelectedProject(project)}>
                    Switch<span className="sr-only"> to {project.name}</span>
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card>
        <CardHeader title="API keys" />
        <p className="p-4 text-ink-secondary">
          Keys are not managed here yet. The API can create a key, but it cannot list or revoke one, so a key made here could never be withdrawn.
        </p>
      </Card>

      <Card>
        <CardHeader title="System" />
        <ApiContent state={health} errorTitle="The system status could not be loaded" rows={1}>
          {(data) => (
            <div className="space-y-4 p-4">
              <DetailList
                items={[
                  ["API", <Badge key="api" tone={data.status === "healthy" ? "success" : "danger"}>{data.status === "healthy" ? "Healthy" : data.status}</Badge>],
                  ["Environment", data.environment],
                  ["Run dispatcher", data.dispatcher],
                ]}
              />
              <p className="text-sm text-ink-secondary">The API reports only its own health. The status of storage, the queue and the model gateway is not available.</p>
            </div>
          )}
        </ApiContent>
      </Card>

      <NewProjectDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(project) => {
          setNotice(`${project.name} was created.`);
          void fetchProjects();
        }}
      />
    </ConsoleShell>
  );
}
