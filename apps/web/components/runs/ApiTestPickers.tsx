"use client";

import { useMemo, type ComponentProps } from "react";
import Link from "next/link";
import { Alert } from "@/components/ui/Feedback";
import { Select } from "@/components/ui/Field";
import { shortId } from "@/lib/format";
import type { ApiOperation, ApiSpec, Page, Target } from "@/lib/types";
import { useApi, type ApiState } from "@/lib/useApi";

interface PickerProps {
  value: string;
  onChange: (value: string) => void;
  field: Omit<ComponentProps<typeof Select>, "value" | "onChange">;
}

function Picker<T extends { id: string }>({
  state,
  label,
  empty,
  href,
  value,
  onChange,
  field,
}: PickerProps & { state: ApiState<Page<T>>; label: (item: T) => string; empty: string; href: string }) {
  const items = state.data?.items ?? [];
  return (
    <div className="space-y-2">
      <Select {...field} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{state.loading ? "Loading…" : items.length ? "Choose one" : empty}</option>
        {value && !items.some((item) => item.id === value) && <option value={value}>{shortId(value)}</option>}
        {items.map((item) => (
          <option key={item.id} value={item.id}>
            {label(item)}
          </option>
        ))}
      </Select>
      {state.error && <Alert tone="warning">The list could not be loaded. {state.error}</Alert>}
      {state.data && items.length === 0 && (
        <p className="text-sm">
          <Link href={href} className="text-accent-hover underline">
            Add one first
          </Link>
        </p>
      )}
      {state.data && state.data.total > items.length && <p className="text-sm text-ink-secondary">Only the first {items.length} are listed.</p>}
    </div>
  );
}

export function TargetPicker(props: PickerProps) {
  const targets = useApi<Page<Target>>("/v1/targets?is_active=true&limit=100");
  return <Picker {...props} state={targets} label={(t) => `${t.name} · ${t.environment}`} empty="No active targets" href="/targets" />;
}

export function ApiSpecPicker(props: PickerProps) {
  const specs = useApi<Page<ApiSpec>>("/v1/api-specs?limit=100");
  return <Picker {...props} state={specs} label={(s) => `${s.name} · version ${s.version} · ${s.operation_count} operations`} empty="No API descriptions" href="/api-specs" />;
}

/** The form keeps lists as JSON text, so that is what this reads and writes. */
function readList(value: string): string[] {
  try {
    const list: unknown = JSON.parse(value || "[]");
    return Array.isArray(list) ? list.map(String) : [];
  } catch {
    return [];
  }
}

export function OperationsPicker({ specId, value, onChange, field }: PickerProps & { specId: string }) {
  const { data, error } = useApi<{ items: ApiOperation[] }>(specId ? `/v1/api-specs/${specId}/operations` : null);
  const chosen = useMemo(() => readList(value), [value]);
  const toggle = (id: string, on: boolean) => {
    const next = on ? [...chosen, id] : chosen.filter((x) => x !== id);
    onChange(next.length > 0 ? JSON.stringify(next) : "");
  };
  if (!specId) return <p className="text-sm">Choose an API description first.</p>;
  if (error) return <Alert tone="warning">The operations could not be loaded. {error}</Alert>;
  return (
    <div role="group" id={field.id} aria-label="Operations" aria-describedby={field["aria-describedby"]} className="max-h-64 overflow-y-auto rounded-md border border-line-strong">
      {!data && <p className="p-3 text-sm text-ink-secondary">Loading…</p>}
      {data?.items.map((operation) => (
        <label key={operation.operation_id} className="flex cursor-pointer items-center gap-2 px-3 py-1.5 text-sm hover:bg-subtle">
          <input
            type="checkbox"
            className="h-4 w-4 shrink-0 accent-accent"
            checked={chosen.includes(operation.operation_id)}
            onChange={(e) => toggle(operation.operation_id, e.target.checked)}
          />
          <span className="w-16 shrink-0 font-mono text-xs font-medium">{operation.method}</span>
          <span className="min-w-0 truncate font-mono" title={operation.path}>
            {operation.path}
          </span>
        </label>
      ))}
    </div>
  );
}
