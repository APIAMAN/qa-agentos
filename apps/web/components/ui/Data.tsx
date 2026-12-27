"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Check, ChevronLeft, ChevronRight, Copy, RefreshCw, Search } from "lucide-react";
import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";
import { Button, IconButton } from "./Button";
import { Card } from "./Card";
import { Input } from "./Field";

export function CopyButton({ value, label, className }: { value: string; label: string; className?: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value); // missing on plain-http sites
      setState("copied");
    } catch {
      setState("failed");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState("idle"), 2000);
  };

  return (
    <span className="inline-flex items-center">
      <IconButton label={label} onClick={copy} className={cn("h-7 w-7", className)}>
        {state === "copied" ? <Check className="h-4 w-4 text-success" /> : <Copy className="h-4 w-4" />}
      </IconButton>
      <span role="status" className={state === "failed" ? "text-sm text-danger" : "sr-only"}>
        {state === "copied" ? "Copied" : state === "failed" ? "Copy failed" : ""}
      </span>
    </span>
  );
}

export function RefreshButton({ onClick, loading }: { onClick: () => void; loading: boolean }) {
  return (
    <Button onClick={onClick} disabled={loading}>
      <RefreshCw aria-hidden="true" className={cn("h-4 w-4", loading && "animate-spin")} />
      Refresh
    </Button>
  );
}

/** Formatted JSON or text in a scrollable box. */
export function CodeBlock({ label, value }: { label: string; value: unknown }) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <div className="rounded-lg border border-line">
      <div className="flex items-center justify-between border-b border-line py-1 pl-3 pr-1">
        <span className="text-sm font-medium text-ink-secondary">{label}</span>
        <CopyButton value={text} label={`Copy ${label.toLowerCase()}`} />
      </div>
      <pre tabIndex={0} aria-label={label} className="max-h-[32rem] overflow-auto whitespace-pre-wrap break-words p-3 font-mono text-sm">
        {text}
      </pre>
    </div>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <Card className="min-w-0 px-4 py-3">
      <p className="text-sm text-ink-secondary">{label}</p>
      <div className="mt-1 break-words text-xl font-semibold tabular-nums">{value}</div>
      {hint && <p className="text-sm text-ink-secondary">{hint}</p>}
    </Card>
  );
}

/** Label and value pairs. Entries without a value show a dash. */
export function DetailList({ items, className }: { items: [string, ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-1 gap-x-8 gap-y-3 sm:grid-cols-2", className)}>
      {items.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-sm text-ink-secondary">{label}</dt>
          <dd className="break-words">{value ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

/** One choice out of a few. */
export function FilterGroup({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { value: string; label: string }[];
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-1">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={option.value === value}
          onClick={() => onChange(option.value)}
          className={cn(
            "h-8 rounded-md px-3 text-sm font-medium transition-colors",
            option.value === value ? "bg-accent-soft text-accent-hover" : "text-ink-secondary hover:bg-subtle hover:text-ink"
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function SearchInput({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return (
    <div className="relative w-full sm:w-72">
      <Search aria-hidden="true" className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted" />
      <Input type="search" aria-label={label} placeholder={label} value={value} onChange={(e) => onChange(e.target.value)} className="pl-9" />
    </div>
  );
}

export function Pagination({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (page: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const first = (page - 1) * pageSize + 1;
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
      <p className="text-sm text-ink-secondary">
        {page > pages ? `Page ${page} is past the end` : `${formatNumber(first)}–${formatNumber(Math.min(total, page * pageSize))} of ${formatNumber(total)}`}
      </p>
      <div className="flex gap-2">
        <Button size="sm" disabled={page <= 1} onClick={() => onPage(Math.min(page - 1, pages))}>
          <ChevronLeft aria-hidden="true" className="h-4 w-4" />
          Previous
        </Button>
        <Button size="sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          Next
          <ChevronRight aria-hidden="true" className="h-4 w-4" />
        </Button>
      </div>
    </nav>
  );
}
