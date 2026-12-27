import { Badge, SeverityBadge } from "@/components/ui/Badge";
import { ButtonLink } from "@/components/ui/Button";
import { CodeBlock } from "@/components/ui/Data";
import type { Run } from "@/lib/types";

interface TestCase {
  id?: string;
  title?: string;
  description?: string;
  type?: string;
  priority?: string;
  preconditions?: string[];
  steps?: string[];
  expected_result?: string;
}

function TextList({ title, items, ordered }: { title: string; items?: string[]; ordered?: boolean }) {
  if (!Array.isArray(items) || items.length === 0) return null;
  const List = ordered ? "ol" : "ul";
  return (
    <div>
      <p className="font-medium">{title}</p>
      <List className={ordered ? "list-decimal pl-5" : "list-disc pl-5"}>
        {items.map((item, i) => (
          <li key={i}>{typeof item === "string" ? item : JSON.stringify(item)}</li>
        ))}
      </List>
    </div>
  );
}

function TestCases({ cases }: { cases: TestCase[] }) {
  return (
    <ul className="divide-y divide-line rounded-lg border border-line">
      {cases.map((testCase, i) => (
        <li key={testCase.id ?? i}>
          <details>
            <summary className="cursor-pointer px-4 py-3">
              <span className="font-mono text-sm text-ink-secondary">{testCase.id}</span> <span className="font-medium">{testCase.title}</span>{" "}
              {testCase.type && <Badge>{testCase.type}</Badge>} {testCase.priority && <Badge>{testCase.priority} priority</Badge>}
            </summary>
            <div className="space-y-3 px-4 pb-4">
              {testCase.description && <p>{testCase.description}</p>}
              <TextList title="Preconditions" items={testCase.preconditions} />
              <TextList title="Steps" items={testCase.steps} ordered />
              {testCase.expected_result && (
                <div>
                  <p className="font-medium">Expected result</p>
                  <p>{testCase.expected_result}</p>
                </div>
              )}
            </div>
          </details>
        </li>
      ))}
    </ul>
  );
}

/** Readable view of the outputs we know, always with the full JSON below. */
export function RunOutput({ run }: { run: Run }) {
  const output = run.output_payload;
  if (!output) {
    return (
      <p className="py-8 text-center text-ink-secondary">
        {run.status === "succeeded" ? "This run finished without output." : run.finished_at ? "This run ended without output." : "The output appears here when the run finishes."}
      </p>
    );
  }
  const cases = Array.isArray(output.test_cases) ? (output.test_cases as TestCase[]) : null;
  const isBug = run.resolved_agent?.slug === "bug-analyzer" && typeof output.title === "string";
  return (
    <div className="space-y-4">
      {isBug && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line px-4 py-3">
          <div className="min-w-0 space-y-1">
            <p className="font-medium">{String(output.title)}</p>
            {typeof output.severity === "string" && <SeverityBadge severity={output.severity} />}
          </div>
          <ButtonLink href={`/runs/${run.id}/report`}>Open bug report</ButtonLink>
        </div>
      )}
      {typeof output.summary === "string" && <p>{output.summary}</p>}
      {cases && (
        <>
          <h2 className="font-semibold">Test cases ({cases.length})</h2>
          <TestCases cases={cases} />
        </>
      )}
      <CodeBlock label="Output JSON" value={output} />
    </div>
  );
}
