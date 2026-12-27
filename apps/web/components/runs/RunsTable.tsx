import Link from "next/link";
import { StatusBadge } from "@/components/ui/Badge";
import { CopyButton } from "@/components/ui/Data";
import { Table, Td, Th } from "@/components/ui/Table";
import { formatCost, formatDateTime, formatDuration, formatNumber, runDurationMs, shortId } from "@/lib/format";
import { agentLabel, describeInput } from "@/lib/runs";
import type { Run } from "@/lib/types";

export function RunsTable({ runs, label = "Runs" }: { runs: Run[]; label?: string }) {
  return (
    <Table label={label}>
      <thead>
        <tr>
          <Th>Run</Th>
          <Th>Status</Th>
          <Th className="hidden md:table-cell">Created</Th>
          <Th numeric className="hidden lg:table-cell">
            Duration
          </Th>
          <Th numeric className="hidden lg:table-cell">
            Tokens
          </Th>
          <Th numeric className="hidden lg:table-cell">
            Cost
          </Th>
        </tr>
      </thead>
      <tbody>
        {runs.map((run) => (
          <tr key={run.id} className="hover:bg-canvas">
            <Td className="w-full max-w-0">
              <Link href={`/runs/${run.id}`} className="font-medium text-ink hover:text-accent-hover hover:underline">
                {agentLabel(run)}
              </Link>
              {run.resolved_agent?.version && <span className="ml-2 text-sm text-ink-secondary">v{run.resolved_agent.version}</span>}
              <p className="truncate text-sm text-ink-secondary">{describeInput(run.input_payload)}</p>
              <p className="flex items-center font-mono text-xs text-ink-secondary">
                {shortId(run.id)}
                <CopyButton value={run.id} label={`Copy run ID ${shortId(run.id)}`} />
              </p>
            </Td>
            <Td>
              <StatusBadge status={run.status} />
            </Td>
            <Td className="hidden whitespace-nowrap text-ink-secondary md:table-cell">{formatDateTime(run.created_at)}</Td>
            <Td numeric className="hidden whitespace-nowrap lg:table-cell">
              {formatDuration(runDurationMs(run))}
            </Td>
            <Td numeric className="hidden lg:table-cell">
              {formatNumber(run.tokens_input + run.tokens_output)}
            </Td>
            <Td numeric className="hidden lg:table-cell">
              {formatCost(run.cost_usd)}
            </Td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
