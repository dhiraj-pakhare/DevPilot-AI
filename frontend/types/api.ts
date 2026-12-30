export type ExecutionStatus =
  | "pending"
  | "running"
  | "completed"
  | "partial"
  | "needs_clarification"
  | "needs_review"
  | "blocked"
  | "incomplete"
  | "failed";

export type TestStatus =
  | "passed"
  | "failed"
  | "timed_out"
  | "environment_error"
  | "unsupported"
  | "skipped"
  | "not_run";

export type ReviewVerdict = "approved" | "changes_requested" | "rejected" | "incomplete";
export type ReviewSeverity = "critical" | "high" | "medium" | "low" | "informational";

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
  timestamp: string;
  python_version: string;
  platform: string;
  tools: {
    git: boolean;
    docker: boolean;
    ollama: boolean;
  };
}

export interface ProviderHealthInfo {
  provider: string;
  configured: boolean;
  available: boolean;
  selected_model: string;
  status: "ok" | "not_configured" | "unavailable" | "model_missing" | "error";
  detail: string | null;
  available_models: string[] | null;
}

export interface LLMHealthResponse {
  configured_provider: string;
  status: string;
  available: boolean;
  selected_model: string;
  detail: string | null;
  providers: ProviderHealthInfo[];
}

export interface RepositorySummary {
  id: number;
  url: string;
  owner: string;
  name: string;
  default_branch: string | null;
  commit_sha: string | null;
  status: string;
  primary_language: string | null;
  languages: Record<string, number>;
  total_files: number;
  total_size_bytes: number;
  skipped_files_count: number;
  created_at: string;
  updated_at: string;
}

export interface RepositoryDetail extends RepositorySummary {
  local_path: string;
  error_message: string | null;
  skipped_files_summary: Record<string, number>;
  directory_tree: Record<string, unknown>;
}

export interface IndexStatusResponse {
  repository_id: number;
  index_status: string;
  index_error: string | null;
  indexed_files_count: number;
  indexed_chunks_count: number;
  embedding_provider: string | null;
  embedding_model: string | null;
  last_indexed_at: string | null;
}

export interface IndexRunResponse extends IndexStatusResponse {
  added_files: number;
  modified_files: number;
  removed_files: number;
  unchanged_files: number;
  parse_errors: number;
  duration_ms: number;
}

export interface SearchResultItem {
  chunk_id: number;
  repository_id: number;
  file_path: string;
  language: string;
  symbol_name: string;
  symbol_type: string;
  parent_symbol: string | null;
  signature: string | null;
  start_line: number;
  end_line: number;
  score: number;
  retrieval_method: "hybrid" | "bm25" | "vector";
  bm25_rank: number | null;
  vector_rank: number | null;
  source_code: string;
}

export interface SearchResponse {
  repository_id: number;
  query: string;
  mode: "hybrid" | "bm25" | "vector";
  total_results: number;
  results: SearchResultItem[];
}

export interface TaskCreateRequest {
  repository_id: number;
  issue_description: string;
  include_developer?: boolean;
  include_test_runner?: boolean;
  include_debug_review?: boolean;
}

export interface TaskCreateResponse {
  execution_id: string;
  status: ExecutionStatus;
}

export interface TaskDetail {
  execution_id: string;
  repository_id: number;
  issue_description: string;
  status: ExecutionStatus;
  current_node: string | null;
  detected_languages: Record<string, number>;
  retrieved_chunks: Array<Record<string, unknown>>;
  issue_analysis: Record<string, unknown> | null;
  acceptance_criteria: string[];
  implementation_plan: Record<string, unknown> | null;
  workspace_path: string | null;
  patch_status: string;
  change_summary: string | null;
  test_status: string;
  errors: Array<{ node?: string; code?: string; message?: string }>;
  execution_metadata: Record<string, unknown>;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  updated_at: string;
}

export interface FileChangeItem {
  file_path: string;
  operation: "create" | "modify" | "delete";
  plan_step: number | null;
  reason: string;
  original_sha256: string | null;
  modified_sha256: string | null;
  unified_diff: string;
  status: string;
  error_message: string | null;
}

export interface TaskChangesResponse {
  execution_id: string;
  workspace_path: string | null;
  patch_status: string;
  change_summary: string | null;
  total_changes: number;
  changes: FileChangeItem[];
}

export interface TaskDiffResponse {
  execution_id: string;
  patch_status: string;
  unified_diff: string;
  files_changed: string[];
}

export interface TestRunItem {
  test_run_id: string;
  execution_id: string;
  framework: string;
  command_id: string;
  status: TestStatus;
  exit_code: number | null;
  stdout: string;
  stderr: string;
  duration_ms: number;
  container_id: string | null;
  failure_summary: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface DebugAttemptItem {
  attempt_number: number;
  test_run_id: string | null;
  failure_category: string;
  is_environment_failure: boolean;
  root_cause: string;
  why_previous_failed: string;
  affected_files: string[];
  affected_symbols: string[];
  evidence_refs: string[];
  corrective_plan: string;
  decision: string;
  created_at: string;
}

export interface DebugHistoryResponse {
  execution_id: string;
  debug_attempt: number;
  max_debug_attempts: number;
  repeated_failure_count: number;
  attempts: DebugAttemptItem[];
}

export interface ReviewFinding {
  severity: ReviewSeverity;
  file_path: string | null;
  line_number: number | null;
  title: string;
  explanation: string;
  suggested_correction: string;
}

export interface CodeReviewResponse {
  execution_id: string;
  verdict: ReviewVerdict | null;
  review: {
    verdict?: ReviewVerdict;
    summary?: string;
    findings?: ReviewFinding[];
    test_evidence?: string;
    confidence?: number;
  } | null;
}

export interface ApprovalRecord {
  id: number;
  execution_id: string;
  decision: string;
  diff_sha256: string;
  review_verdict: string | null;
  test_status: string;
  decided_by: string;
  comment: string | null;
  created_at: string;
}

export interface ApprovalSummaryResponse {
  execution_id: string;
  repository_id: number;
  issue_description: string;
  execution_status: string;
  approval_status: string;
  diff_sha256: string;
  unified_diff: string;
  files_changed: string[];
  implementation_plan: Record<string, unknown> | null;
  test_status: string;
  debug_attempts: number;
  review_verdict: string | null;
  blocking_findings_count: number;
  unresolved_findings: ReviewFinding[];
  can_approve: boolean;
  blocking_reasons: string[];
  latest_decision: ApprovalRecord | null;
  history: ApprovalRecord[];
}

export interface PullRequestItem {
  id: number;
  execution_id: string;
  repository_id: number;
  branch_name: string;
  base_branch: string;
  commit_sha: string | null;
  pr_number: number | null;
  pr_url: string | null;
  is_draft: boolean;
  status: string;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface MetricsResponse {
  total_repositories: number;
  total_tasks: number;
  total_pull_requests: number;
  total_test_runs: number;
  total_debug_attempts: number;
  task_status_counts: Record<string, number>;
  test_status_counts: Record<string, number>;
  failure_category_counts: Record<string, number>;
  provider_usage_counts: Record<string, number>;
  total_tokens_consumed: number;
  avg_execution_duration_ms: number | null;
  avg_debug_attempts_per_task: number | null;
  benchmark_status: string;
}
