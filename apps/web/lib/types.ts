/** Response shapes of the QA AgentOS API (apps/api/src/qa_agentos/modules/<module>/schemas.py). */

export interface User {
  id: string;
  email: string;
  full_name: string | null;
  role: string;
  is_active: boolean;
}

export interface Project {
  id: string;
  name: string;
  slug: string;
  description?: string | null;
  is_active: boolean;
  created_at: string;
}

/** Paged lists: `total` counts every match, `items` holds this page only. */
export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

/** One model chosen for a run, as saved on the run (runtime/gateway/resolution.py). */
export interface ResolvedModel {
  provider?: string;
  name?: string;
  gateway_model_key?: string;
  capabilities?: string[];
  structured_output?: boolean;
  context_window?: number;
}

export type RunStatus =
  | "queued"
  | "preparing"
  | "running"
  | "waiting_for_approval"
  | "succeeded"
  | "failed"
  | "cancelled";

export interface Run {
  id: string;
  project_id: string;
  agent_version_id: string;
  status: RunStatus | string;
  input_payload: Record<string, unknown>;
  output_payload: Record<string, unknown> | null;
  error_code: string | null;
  error_message: string | null;
  error: Record<string, unknown> | null;
  resolved_agent: { slug?: string; kind?: string; version?: string; prompt_hash?: string } | null;
  resolved_models: Record<string, ResolvedModel>;
  tokens_input: number;
  tokens_output: number;
  cost_usd: number;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
  replayed_from: string | null;
  idempotency_key: string | null;
  attempt: number;
}

export interface Approval {
  id: string;
  run_id: string;
  project_id: string;
  action_type: string;
  prompt_text: string;
  status: "pending" | "approved" | "rejected" | string;
  decision_by: string | null;
  decision_note: string | null;
  created_at: string;
  decided_at: string | null;
  run_summary: string | null;
}

export interface Artifact {
  id: string;
  project_id: string;
  run_id: string | null;
  name: string;
  artifact_type: string;
  minio_key: string;
  content_hash: string;
  file_size_bytes: number;
  created_at: string;
  download_url: string | null;
  run_status: string | null;
  /** May contain customer data, e.g. recorded requests and responses. */
  sensitive?: boolean;
}

export interface RunStep {
  id: string;
  run_id: string;
  step_number: number;
  step_type: string;
  node: string;
  attempt: number;
  input_data: Record<string, unknown>;
  output_data: Record<string, unknown> | null;
  status: string;
  latency_ms: number | null;
  tokens_input: number;
  tokens_output: number;
  error: Record<string, unknown> | null;
  created_at: string;
  finished_at: string | null;
}

/** The parts of JSON Schema that the forms and the catalogue read. */
export interface JsonSchema {
  type?: string | string[];
  title?: string;
  description?: string;
  default?: unknown;
  enum?: string[];
  format?: string;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
  items?: JsonSchema;
  properties?: Record<string, JsonSchema>;
  required?: string[];
  /** Alternatives: the input needs the fields of exactly one. */
  oneOf?: { required?: string[] }[];
  /** Names of `properties` in the order a form shows them; the others follow. */
  "x-order"?: string[];
}

export interface ModelRequirement {
  capabilities?: string[];
  min_context_window?: number;
  structured_output?: boolean;
}

interface AgentBase {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  agent_type: string;
  is_active: boolean;
  created_at: string;
  version: string | null;
  status: string | null;
  input_schema: JsonSchema | null;
  output_schema: JsonSchema | null;
  parameters: Record<string, unknown> | null;
  permissions: string[];
  allowed_tools: string[];
  model_requirements: Record<string, ModelRequirement> | null;
}

export interface Agent extends AgentBase {
  available_versions: string[];
}

export interface AgentVersion {
  id: string;
  agent_id: string;
  version: string;
  status: string;
  parameters: Record<string, unknown>;
  permissions: string[];
  allowed_tools: string[];
  model_requirements: Record<string, ModelRequirement>;
  input_schema: JsonSchema;
  output_schema: JsonSchema;
  prompt_hash: string | null;
  activated_at: string | null;
  created_at: string;
}

export interface AgentDetail extends AgentBase {
  active_version: AgentVersion | null;
  versions: AgentVersion[];
}

export type Severity = "critical" | "high" | "medium" | "low";

interface Usage {
  calls: number;
  failed_calls: number;
  tokens_input: number;
  tokens_output: number;
  cost_usd: number;
  latency_ms: number;
}

export interface BugReport {
  id: string;
  title: string;
  severity: Severity;
  category: string;
  summary: string;
  root_cause: string | null;
  signature: string | null;
  evidence: { signature?: string | null; detail?: string }[];
  repro_steps: string[];
  affected_component?: string | null;
  confidence?: number | null;
  grounded: boolean;
  is_duplicate: boolean;
  match: { method?: string; similarity?: number | null; threshold?: number | null } | null;
  cluster: { id: string; title: string; severity: string; report_count: number } | null;
  related_bugs: { id: string; run_id: string; title: string; severity: string; created_at: string | null }[];
}

/** Mirrors modules/reports/report.schema.json. Exported versions may use an older schema version. */
export interface RunReport {
  schema_version: string;
  generated_at: string;
  run: {
    id: string;
    status: string;
    /** The run's status, or what its tests found if they were carried out. */
    verdict: "succeeded" | "failed" | "cancelled" | "incomplete" | "passed" | "inconclusive";
    is_final: boolean;
    agent: { slug: string | null; name: string | null; version: string | null };
    attempt_count: number;
    finished_at: string | null;
    duration_ms: number | null;
  };
  error: { code: string | null; message: string | null; details: Record<string, unknown> | null } | null;
  attempts: { attempt: number | null; kind: string; at: string | null }[];
  status_timeline: { seq: number; from_status: string | null; to_status: string; event: string | null; at: string | null }[];
  steps: {
    step_number: number;
    attempt: number;
    node: string;
    step_type: string;
    status: string;
    latency_ms: number | null;
    tokens_input: number;
    tokens_output: number;
    error: Record<string, unknown> | null;
  }[];
  model_usage: { totals: Usage; by_model: { capability: string; gateway_model_key: string; usage: Usage }[] };
  approvals: {
    id: string;
    action_type: string;
    prompt_text: string;
    status: string;
    decision_note: string | null;
    created_at: string | null;
    decided_at: string | null;
  }[];
  artifacts: { id: string; name: string; artifact_type: string; content_hash: string; file_size_bytes: number }[];
  bug?: BugReport | null;
}

export interface ReportVersion {
  id: string;
  version: number;
  verdict: string;
  content_hash: string;
  created_at: string;
  report_url: string;
  json_artifact: { id: string; href: string } | null;
  html_artifact: { id: string; href: string } | null;
}

export interface Target {
  id: string;
  name: string;
  environment: string;
  description: string | null;
  allowed_origins: string[];
  allowed_methods: string[];
  allow_private_network: boolean;
  allow_state_changes: boolean;
  limits: Record<string, number>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/** The API never returns the secret values. */
export interface Credential {
  id: string;
  name: string;
  kind: string;
  origins: string[];
  created_at: string;
  updated_at: string;
}

export interface ApiSpec {
  id: string;
  name: string;
  version: number;
  title: string;
  api_version: string;
  openapi_version: string;
  operation_count: number;
  servers: string[];
  security_schemes: string[];
  warnings: string[];
  created_at: string;
}

export interface ApiOperation {
  operation_id: string;
  method: string;
  path: string;
  summary: string;
  security: { scheme: string }[][];
  /** Why requests to it cannot be built; empty if they can. */
  unsupported: string[];
}

export interface TestSuite {
  id: string;
  name: string;
  version: number;
  engine: string;
  case_count: number;
  target_id: string;
  source_run_id: string | null;
  created_at: string;
}

export interface TestSuiteDetail extends TestSuite {
  cases: { case_id: string; description: string }[];
}

export interface TestExecution {
  id: string;
  attempt: number;
  target_name: string;
  status: string;
  verdict: string | null;
  error: { code?: string; message?: string } | null;
  started_at: string;
  finished_at: string | null;
  counts: Record<string, number>;
}

export interface TestCaseResult {
  case_id: string;
  position: number;
  title: string;
  status: string;
  duration_ms: number | null;
  failure: { category?: string; message?: string } | null;
  assertions: { assertion_id: string; passed: boolean; message?: string | null }[];
  retries: number;
}

export interface TestResults extends Page<TestCaseResult> {
  /** Oldest first; `items` are the cases of the last one. */
  executions: TestExecution[];
  notes: string[];
}
