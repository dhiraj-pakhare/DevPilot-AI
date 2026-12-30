import type {
  ApprovalSummaryResponse,
  CodeReviewResponse,
  DebugHistoryResponse,
  HealthResponse,
  IndexRunResponse,
  IndexStatusResponse,
  LLMHealthResponse,
  MetricsResponse,
  PullRequestItem,
  RepositoryDetail,
  RepositorySummary,
  SearchResponse,
  TaskChangesResponse,
  TaskCreateRequest,
  TaskCreateResponse,
  TaskDetail,
  TaskDiffResponse,
  TestRunItem,
} from "@/types/api";

// Browser requests always route through the same-origin Next.js server-side proxy
// so BACKEND_API_TOKEN, APPROVAL_API_TOKEN, and the tunnel URL stay server-side.
export const API_BASE_URL = "/api/proxy";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

interface RequestOptions extends RequestInit {
  timeoutMs?: number;
  baseUrl?: string;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { timeoutMs = 15000, baseUrl = API_BASE_URL, headers, ...rest } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  // Strip leading `/api` when routing through `/api/proxy` so `/api/health` -> `/api/proxy/health`.
  const normalizedPath = baseUrl === "/api/proxy" ? path.replace(/^\/api(?=\/|$)/, "") : path;

  try {
    const response = await fetch(`${baseUrl}${normalizedPath}`, {
      ...rest,
      headers: {
        "Content-Type": "application/json",
        ...(headers || {}),
      },
      signal: controller.signal,
      cache: "no-store",
    });

    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try {
        const body = (await response.json()) as { detail?: string };
        if (typeof body?.detail === "string") {
          detail = body.detail;
        }
      } catch {
        // Use fallback status text.
      }
      throw new ApiError(response.status, detail);
    }

    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError(504, "Backend request timed out.");
    }
    throw new ApiError(503, "Unable to reach the DevPilot AI backend.");
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  health: () => apiRequest<HealthResponse>("/api/health", { timeoutMs: 5000 }),
  llmHealth: () => apiRequest<LLMHealthResponse>("/api/llm/health", { timeoutMs: 8000 }),
  metrics: () => apiRequest<MetricsResponse>("/api/metrics", { timeoutMs: 8000 }),

  // Repositories
  listRepositories: () => apiRequest<RepositorySummary[]>("/api/repositories"),
  getRepository: (id: number) => apiRequest<RepositoryDetail>(`/api/repositories/${id}`),
  connectRepository: (url: string) =>
    apiRequest<RepositoryDetail>("/api/repositories/connect", {
      method: "POST",
      body: JSON.stringify({ url }),
      timeoutMs: 120000,
    }),
  getIndexStatus: (id: number) => apiRequest<IndexStatusResponse>(`/api/repositories/${id}/index-status`),
  indexRepository: (id: number, forceReindex = false) =>
    apiRequest<IndexRunResponse>(`/api/repositories/${id}/index`, {
      method: "POST",
      body: JSON.stringify({ force_reindex: forceReindex }),
      timeoutMs: 120000,
    }),
  searchRepository: (
    id: number,
    payload: { query: string; mode?: "hybrid" | "bm25" | "vector"; top_k?: number; language?: string }
  ) =>
    apiRequest<SearchResponse>(`/api/repositories/${id}/search`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Tasks & Executions
  listTasks: () => apiRequest<TaskDetail[]>("/api/tasks"),
  createTask: (payload: TaskCreateRequest) =>
    apiRequest<TaskCreateResponse>("/api/tasks", {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: 180000,
    }),
  getTask: (executionId: string) => apiRequest<TaskDetail>(`/api/tasks/${executionId}`),
  getTaskChanges: (executionId: string) =>
    apiRequest<TaskChangesResponse>(`/api/tasks/${executionId}/changes`),
  getTaskDiff: (executionId: string) =>
    apiRequest<TaskDiffResponse>(`/api/tasks/${executionId}/diff`),
  getTestRuns: (executionId: string) =>
    apiRequest<TestRunItem[]>(`/api/tasks/${executionId}/test-runs`),
  runTests: (executionId: string, commandId?: string) =>
    apiRequest<TestRunItem>(`/api/tasks/${executionId}/test`, {
      method: "POST",
      body: JSON.stringify(commandId ? { command_id: commandId } : {}),
      timeoutMs: 180000,
    }),
  getDebugHistory: (executionId: string) =>
    apiRequest<DebugHistoryResponse>(`/api/tasks/${executionId}/debug-history`),
  getReview: (executionId: string) =>
    apiRequest<CodeReviewResponse>(`/api/tasks/${executionId}/review`),
  getApproval: (executionId: string) =>
    apiRequest<ApprovalSummaryResponse>(`/api/tasks/${executionId}/approval`),
  getTaskPR: (executionId: string) =>
    apiRequest<PullRequestItem>(`/api/tasks/${executionId}/pull-request`),
  listPRs: () => apiRequest<PullRequestItem[]>("/api/pull-requests"),

  // Server-side mediated approval & PR mutation routes (APPROVAL_API_TOKEN never enters browser JS)
  submitApproval: (
    executionId: string,
    payload: {
      decision: "approved" | "changes_requested";
      decided_by: string;
      comment?: string;
      expected_diff_sha256?: string;
    }
  ) =>
    apiRequest<ApprovalSummaryResponse>(`/api/tasks/${executionId}/approval`, {
      baseUrl: "",
      method: "POST",
      body: JSON.stringify(payload),
    }),
  rejectTask: (executionId: string, payload: { decided_by: string; comment?: string }) =>
    apiRequest<ApprovalSummaryResponse>(`/api/tasks/${executionId}/reject`, {
      baseUrl: "",
      method: "POST",
      body: JSON.stringify(payload),
    }),
  createPullRequest: (executionId: string) =>
    apiRequest<PullRequestItem>(`/api/tasks/${executionId}/pull-request`, {
      baseUrl: "",
      method: "POST",
      timeoutMs: 60000,
    }),
};
