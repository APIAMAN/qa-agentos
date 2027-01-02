"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Play } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { CodeBlock } from "@/components/ui/Data";
import { Alert } from "@/components/ui/Feedback";
import { Field, Input, Select, Textarea } from "@/components/ui/Field";
import { ApiError, errorMessage, readJson } from "@/lib/api";
import { cn } from "@/lib/cn";
import { buildInput, fieldKind, fieldLabel, initialValues, isRequired, orderedProperties, serverFieldErrors, type FormValue, type FormValues } from "@/lib/schemaForm";
import type { Agent, JsonSchema, Run } from "@/lib/types";
import { ApiSpecPicker, OperationsPicker, TargetPicker } from "./ApiTestPickers";
import { LogArtifactPicker } from "./LogArtifactPicker";

function SchemaField({
  name,
  schema,
  required,
  value,
  values,
  error,
  onChange,
}: {
  name: string;
  schema: JsonSchema;
  required: boolean;
  value: FormValue;
  /** Of the whole form: some fields offer choices that depend on another one. */
  values: FormValues;
  error?: string;
  onChange: (value: FormValue) => void;
}) {
  const kind = fieldKind(name, schema);
  const label = fieldLabel(name, schema);

  if (kind === "multi") {
    const chosen = Array.isArray(value) ? value : [];
    return (
      <fieldset className="space-y-1.5">
        <legend className="text-sm font-medium">{label}</legend>
        <div className="flex flex-wrap gap-2">
          {schema.items?.enum?.map((option) => (
            <label
              key={option}
              className={cn(
                "flex h-8 cursor-pointer items-center gap-2 rounded-md border px-3 text-sm",
                chosen.includes(option) ? "border-accent bg-accent-soft text-accent-hover" : "border-line bg-surface text-ink-secondary"
              )}
            >
              <input
                type="checkbox"
                className="accent-accent"
                checked={chosen.includes(option)}
                onChange={(e) => onChange(e.target.checked ? [...chosen, option] : chosen.filter((x) => x !== option))}
              />
              {option}
            </label>
          ))}
        </div>
        {schema.description && <p className="text-sm text-ink-secondary">{schema.description}</p>}
        {error && <p className="text-sm text-danger">{error}</p>}
      </fieldset>
    );
  }

  if (kind === "boolean") {
    return (
      <div className="space-y-1">
        <label className="flex items-center gap-2 text-sm font-medium">
          <input type="checkbox" className="h-4 w-4 accent-accent" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
          {label}
        </label>
        {schema.description && <p className="text-sm text-ink-secondary">{schema.description}</p>}
      </div>
    );
  }

  const text = String(value ?? "");
  return (
    <Field label={label} hint={schema.description} error={error} required={required}>
      {(field) => {
        if (name === "log_artifact_id") return <LogArtifactPicker field={field} value={text} onChange={onChange} />;
        if (name === "target_id") return <TargetPicker field={field} value={text} onChange={onChange} />;
        if (name === "api_spec_id") return <ApiSpecPicker field={field} value={text} onChange={onChange} />;
        if (name === "operations" && "api_spec_id" in values) return <OperationsPicker field={field} specId={String(values.api_spec_id)} value={text} onChange={onChange} />;
        if (kind === "enum") {
          return (
            <Select {...field} value={text} onChange={(e) => onChange(e.target.value)}>
              <option value="">Not set</option>
              {schema.enum?.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </Select>
          );
        }
        if (kind === "multiline" || kind === "json") {
          return <Textarea {...field} rows={5} maxLength={schema.maxLength} value={text} onChange={(e) => onChange(e.target.value)} className={cn(kind === "json" && "font-mono")} />;
        }
        return (
          <Input
            {...field}
            type={kind === "number" ? "number" : "text"}
            step={kind === "number" ? "any" : undefined}
            min={schema.minimum}
            max={schema.maximum}
            maxLength={schema.maxLength}
            value={text}
            onChange={(e) => onChange(e.target.value)}
          />
        );
      }}
    </Field>
  );
}

function valuesFor(agent: Agent, preset: FormValues): FormValues {
  const values = initialValues(agent.input_schema);
  for (const key of Object.keys(values)) if (key in preset && typeof values[key] === "string") values[key] = preset[key];
  return values;
}

export function RunLauncherForm({ agents, initialSlug, preset }: { agents: Agent[]; initialSlug: string | null; preset: FormValues }) {
  const router = useRouter();
  const { apiFetch } = useAuth();
  const [agent, setAgent] = useState<Agent>(() => agents.find((a) => a.slug === initialSlug) ?? agents[0]);
  const [version, setVersion] = useState(agent.version ?? "");
  const [values, setValues] = useState<FormValues>(() => valuesFor(agent, preset));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const chooseAgent = (slug: string) => {
    const next = agents.find((a) => a.slug === slug);
    if (!next) return;
    setAgent(next);
    setVersion(next.version ?? "");
    setValues(valuesFor(next, preset));
    setErrors({});
    setFailure(null);
  };

  const { input, errors: inputErrors } = buildInput(agent.input_schema, values);
  const payload = { agent: agent.slug, ...(version && { version }), input };

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    setFailure(null);
    setErrors(inputErrors);
    if (Object.keys(inputErrors).length > 0) {
      requestAnimationFrame(() => form.querySelector<HTMLElement>("[aria-invalid=true]")?.focus());
      return;
    }
    setSubmitting(true);
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (idempotencyKey.trim()) headers["Idempotency-Key"] = idempotencyKey.trim();
      const run = await readJson<Run>(await apiFetch("/v1/runs", { method: "POST", headers, body: JSON.stringify(payload) }));
      router.push(`/runs/${run.id}`); // the button stays busy until the run page opens
    } catch (err) {
      if (err instanceof ApiError) setErrors(serverFieldErrors(err.details, agent.input_schema));
      setFailure(errorMessage(err));
      setSubmitting(false);
    }
  };

  // A saved suite is started from its own page, so its field shows only when it is already filled in.
  const properties = orderedProperties(agent.input_schema).filter(([key]) => key !== "suite_id" || preset.suite_id);
  return (
    <form noValidate onSubmit={handleSubmit} className="space-y-6">
      <Card>
        <CardHeader title="Agent" />
        <div className="space-y-4 p-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-[2fr_1fr]">
            <Field label="Agent">
              {(field) => (
                <Select {...field} value={agent.slug} onChange={(e) => chooseAgent(e.target.value)}>
                  {agents.map((a) => (
                    <option key={a.slug} value={a.slug}>
                      {a.name}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Version">
              {(field) => (
                <Select {...field} value={version} onChange={(e) => setVersion(e.target.value)}>
                  {!version && <option value="">No active version</option>}
                  {agent.available_versions.map((v) => (
                    <option key={v} value={v}>
                      {v}
                      {v === agent.version ? " (current)" : ""}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
          {agent.description && <p className="text-ink-secondary">{agent.description}</p>}
        </div>
      </Card>

      <Card>
        <CardHeader title="Input" />
        <div className="space-y-5 p-4">
          {properties.length === 0 && <p className="text-ink-secondary">This agent takes no input.</p>}
          {properties.map(([key, schema]) => (
            <SchemaField
              key={`${agent.slug}.${key}`}
              name={key}
              schema={schema}
              required={isRequired(agent.input_schema, key)}
              value={values[key]}
              values={values}
              error={errors[key]}
              onChange={(value) => {
                // Another description has other operations.
                setValues((prev) => ({ ...prev, ...(key === "api_spec_id" && "operations" in prev && { operations: "" }), [key]: value }));
                setErrors(({ [key]: _fixed, ...rest }) => rest);
              }}
            />
          ))}
        </div>
      </Card>

      <Card className="p-4">
        <details className="space-y-4">
          <summary className="cursor-pointer font-medium">Advanced</summary>
          <Field label="Idempotency key" hint="Sending the same key and input again returns the first run instead of starting another.">
            {(field) => (
              <div className="flex gap-2">
                <Input {...field} value={idempotencyKey} onChange={(e) => setIdempotencyKey(e.target.value)} className="font-mono" />
                <Button onClick={() => setIdempotencyKey(`run_${Date.now()}_${Math.random().toString(36).slice(2, 9)}`)}>Generate</Button>
              </div>
            )}
          </Field>
          <CodeBlock label="Request body" value={payload} />
        </details>
      </Card>

      {failure && <Alert tone="danger">The run was not started. {failure}</Alert>}

      <div className="flex justify-end gap-2">
        <ButtonLink href="/runs">Cancel</ButtonLink>
        <Button type="submit" variant="primary" loading={submitting}>
          {!submitting && <Play aria-hidden="true" className="h-4 w-4" />}
          {submitting ? "Starting…" : "Start run"}
        </Button>
      </div>
    </form>
  );
}
