export type ProjectRole = "engineer" | "reviewer";
export type ReviewMode = "team" | "solo";
export type BatchStatus = "uploading" | "ready";

export type RunStatus =
  | "running"
  | "waiting_clarification"
  | "waiting_design_approval"
  | "waiting_job"
  | "waiting_code_approval"
  | "published"
  | "failed";

export interface RegisterRequest {
  email: string;
  password: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
}

export interface ProjectCreate {
  name: string;
  slug: string;
  review_mode?: ReviewMode;
}

export interface Project {
  id: string;
  name: string;
  slug: string;
  review_mode: ReviewMode;
  roles: ProjectRole[];
}

export interface Member {
  user_id: string;
  email: string;
  roles: ProjectRole[];
}

export interface MemberAdd {
  email: string;
  role: ProjectRole;
}

export interface CsvReadConfig {
  encoding: string;
  delimiter: string;
  quote: string;
  escape: string;
  has_header: boolean;
  skip_rows: number;
  null_tokens: string[];
  date_format: string | null;
  timestamp_format: string | null;
}

export interface SourceFile {
  id: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  read_config: CsvReadConfig;
  read_config_confirmed: boolean;
  columns: string[];
  preview: (string | null)[][];
  warnings: string[];
}

export interface Batch {
  required_files: string[] | null;
  id: string;
  status: BatchStatus;
  files: SourceFile[];
}

export interface ApprovalHistory {
  id: string;
  project_id: string;
  run_id: string;
  gate: "design" | "code";
  decision: "approved" | "returned";
  approver_id: string;
  independent_review: boolean;
  fingerprint: string;
  comment: string | null;
  created_at: string;
  review_note: string | null;
}

export interface RunCreate {
  batch_id: string;
  request_text: string;
}

export interface Run {
  interrupt_id: string | null;
  id: string;
  status: RunStatus;
  current_step: string | null;
  pending: Pending | null;
  error: string | null;
  updated_at: string;
}

export type JobStatus = "queued" | "running" | "succeeded" | "failed";
export type CodeOrigin = "codegen" | "optimizer" | "user_edit";

export interface ModelMetrics {
  model_name: string;
  status: string;
  seconds: number;
  rows_scanned: number | null;
  peak_memory_bytes: number | null;
}

export interface DbtTestResult {
  test_name: string;
  model_name: string;
  status: string;
  failures: number;
}

export interface ExecutionReport {
  compiled: boolean;
  succeeded: boolean;
  models: ModelMetrics[];
  tests: DbtTestResult[];
  quarantine_counts: Record<string, number>;
  total_seconds: number;
  error: string | null;
}

export interface BuildAttempt {
  code_version_id: string;
  version: number;
  origin: CodeOrigin;
  generated_at: string;
  job_status: JobStatus | null;
  queued_at: string | null;
  finished_at: string | null;
  report: ExecutionReport | null;
}

export interface RunBuilds {
  attempts: BuildAttempt[];
}

export interface ClarificationAnswer {
  question: string;
  answer: string;
}

export type ClarificationTopic =
  | "grain"
  | "metric"
  | "key"
  | "cleaning"
  | "update"
  | "dashboard"
  | "other";

export interface ClarificationQuestion {
  topic: ClarificationTopic;
  question: string;
  why: string;
  options: string[];
}

export interface PendingJob {
  kind: "job";
  job_id: string;
  job_kind: string;
}

export interface PendingClarification {
  kind: "clarification";
  questions: ClarificationQuestion[];
}

export interface PendingDesignGate {
  kind: "design_gate";
  design_version_id: string;
  version: number;
  design: DataDesign;
  edited_by_user: boolean;
}

export interface PendingCodeGate {
  kind: "code_gate";
  code_version_id: string;
  version: number;
  origin: CodeOrigin;
  fingerprint: string;
  passed: boolean;
}

export type Pending = PendingJob | PendingClarification | PendingDesignGate | PendingCodeGate;

export interface Justified {
  rationale: string;
  open_questions: string[];
}

export interface FactTable extends Justified {
  name: string;
  grain: string;
  source_tables: string[];
  measures: string[];
  dimension_keys: string[];
}

export interface Band {
  label: string;
  condition: string;
}

export interface DimensionTable extends Justified {
  name: string;
  business_key: string[];
  source_table: string;
  attributes: string[];
  bands?: Band[];
}

export interface KeyDefinition extends Justified {
  table: string;
  columns: string[];
  kind: "primary" | "business" | "composite";
}

export interface RelationshipDefinition extends Justified {
  child_table: string;
  child_columns: string[];
  parent_table: string;
  parent_columns: string[];
  cardinality: "many_to_one" | "one_to_one";
}

export interface MetricDefinition extends Justified {
  name: string;
  definition: string;
  expression: string;
  fact_table: string;
  format?: "number" | "percent";
}

export interface CleaningRule extends Justified {
  table: string;
  columns: string[];
  condition: string;
  action: "quarantine" | "fail_pipeline" | "set_default" | "deduplicate";
  default_value: string | null;
}

export interface UpdatePolicy extends Justified {
  mode: "snapshot_replace";
  required_files: string[];
}

export interface CardSpec {
  key: string;
  title: string;
  type: "kpi" | "line" | "bar" | "combo" | "heatmap" | "table" | "scatter";
  metric: string;
  dimension: string | null;
  second_metric?: string | null;
  second_dimension?: string | null;
  page?: string | null;
}

export interface DashboardPage {
  title: string;
  question: string;
}

export interface DashboardRequirements extends Justified {
  pages?: DashboardPage[];
  metrics: string[];
  dimensions: string[];
  filters: string[];
  cards: CardSpec[];
}

export interface Constraint {
  layer: "silver" | "mart";
  model: string;
  columns: string[];
  kind: "not_null" | "unique" | "accepted_values" | "relationship" | "expression";
  params: Record<string, string | string[]>;
  evidence: string | null;
}

export interface DataDesign {
  facts: FactTable[];
  dimensions: DimensionTable[];
  keys: KeyDefinition[];
  relationships: RelationshipDefinition[];
  metrics: MetricDefinition[];
  cleaning_rules: CleaningRule[];
  update_policy: UpdatePolicy;
  dashboard: DashboardRequirements;
  constraints: Constraint[];
  assumptions: string[];
}

export interface DesignDecision {
  interrupt_id: string;
  design_version_id: string;
  decision: "approve" | "return";
  edited_design?: DataDesign | null;
  comment?: string | null;
}

export interface CodeDecision {
  decision: "approve" | "return";
  fingerprint: string;
  comment?: string | null;
}

export interface FileEdit {
  path: string;
  content: string;
}

export interface CodeFile {
  path: string;
  content: string | null;
  previous: string | null;
  editable: boolean;
}

export interface CodeView {
  code_version_id: string;
  version: number;
  origin: CodeOrigin;
  previous_version: number | null;
  files: CodeFile[];
}

export type RewriteDecision = "kept" | "wrong_result" | "run_error" | "not_faster" | "timeout";

export interface RewriteEvidence {
  source: string;
  idea: string;
  run_error: string | null;
  equivalence: {
    equivalent: boolean;
    schema_diff: string[];
    only_in_left: number;
    only_in_right: number;
  } | null;
  speed: {
    baseline_median: number;
    candidate_median: number;
    relative_improvement: number;
    required_improvement: number;
  } | null;
}

export interface Rewrite {
  model_name: string;
  decision: RewriteDecision;
  original_sql: string;
  candidate_sql: string;
  evidence: RewriteEvidence;
}

export interface DashboardCard {
  key: string;
  title: string;
  kind: string;
  page: string | null;
  display: string;
  metric: string;
  dimension: string | null;
  second_metric: string | null;
  second_dimension: string | null;
  sql: string;
  filters: string[];
}

export interface Evidence {
  code_version_id: string;
  version: number;
  origin: CodeOrigin;
  fingerprint: string;
  passed: boolean;
  report: ExecutionReport;
  baseline: ExecutionReport | null;
  rewrites: Rewrite[];
  dashboard: DashboardCard[];
  dashboard_url: string | null;
}

export interface PullRequestCreate {
  owner: string;
  repo: string;
  base_branch?: string;
}
