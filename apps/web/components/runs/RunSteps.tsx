import { Badge, StatusBadge } from "@/components/ui/Badge";
import { CodeBlock } from "@/components/ui/Data";
import { formatDuration, formatNumber } from "@/lib/format";
import type { RunStep } from "@/lib/types";

const isEmpty = (value: Record<string, unknown> | null) => !value || Object.keys(value).length === 0;

export function RunSteps({ steps, finished }: { steps: RunStep[]; finished: boolean }) {
  if (steps.length === 0) {
    return <p className="py-8 text-center text-ink-secondary">{finished ? "No steps were recorded for this run." : "Steps appear here as the run makes progress."}</p>;
  }
  return (
    <ol className="space-y-3">
      {steps.map((step) => (
        <li key={step.id} className="rounded-lg border border-line p-4">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-sm text-ink-secondary">{step.step_number}</span>
            <span className="min-w-0 break-words font-medium">{step.node}</span>
            <Badge>{step.step_type}</Badge>
            {step.attempt > 1 && <Badge>Attempt {step.attempt}</Badge>}
            <span className="ml-auto flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-ink-secondary">
              {step.tokens_input + step.tokens_output > 0 && <span>{formatNumber(step.tokens_input + step.tokens_output)} tokens</span>}
              {step.latency_ms !== null && <span>{formatDuration(step.latency_ms)}</span>}
              <StatusBadge status={step.status} />
            </span>
          </div>
          {[
            { label: "Error", value: step.error },
            { label: "Output", value: step.output_data },
            { label: "Input", value: step.input_data },
          ]
            .filter(({ value }) => !isEmpty(value))
            .map(({ label, value }) => (
              <details key={label} open={label === "Error"} className="mt-2">
                <summary className="cursor-pointer text-sm font-medium text-accent-hover">{label}</summary>
                <div className="mt-2">
                  <CodeBlock label={`Step ${step.step_number} ${label.toLowerCase()}`} value={value} />
                </div>
              </details>
            ))}
        </li>
      ))}
    </ol>
  );
}
