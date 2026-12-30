"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { DiffViewer } from "@/components/DiffViewer";
import { StatusBadge } from "@/components/StatusBadge";
import { useTaskStream } from "@/hooks/useTaskStream";
import { api, ApiError } from "@/lib/api";
import { cn, formatDate } from "@/lib/utils";
import type {
  ApprovalSummaryResponse,
  CodeReviewResponse,
  DebugHistoryResponse,
  PullRequestItem,
  TaskChangesResponse,
  TaskDetail,
  TestRunItem,
} from "@/types/api";

type Tab = "overview" | "diff" | "tests" | "debug" | "review" | "approval";

const WORKFLOW_NODES = [
  "repository_analyzer",
  "issue_understanding",
  "planning_agent",
  "developer_agent",
  "test_runner",
  "debugger_agent",
  "code_reviewer",
];

export default function ExecutionWorkspacePage() {
  const params = useParams<{ id: string }>();
  const executionId = params.id;

  const [tab, setTab] = useState<Tab>("overview");
  const [initialTask, setInitialTask] = useState<TaskDetail | null>(null);
  const [changes, setChanges] = useState<TaskChangesResponse | null>(null);
  const [testRuns, setTestRuns] = useState<TestRunItem[]>([]);
  const [debugHistory, setDebugHistory] = useState<DebugHistoryResponse | null>(null);
  const [review, setReview] = useState<CodeReviewResponse | null>(null);
  const [approval, setApproval] = useState<ApprovalSummaryResponse | null>(null);
  const [pr, setPr] = useState<PullRequestItem | null>(null);
  const [decidedBy, setDecidedBy] = useState("");
  const [comment, setComment] = useState("");
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const { task, connectionMode } = useTaskStream(executionId, initialTask);

  const loadAll = async () => {
    try {
      const [t, ch, tr, dh, rv, ap] = await Promise.all([
        api.getTask(executionId),
        api.getTaskChanges(executionId),
        api.getTestRuns(executionId),
        api.getDebugHistory(executionId),
        api.getReview(executionId),
        api.getApproval(executionId),
      ]);
      setInitialTask(t);
      setChanges(ch);
      setTestRuns(tr);
      setDebugHistory(dh);
      setReview(rv);
      setApproval(ap);
      try {
        setPr(await api.getTaskPR(executionId));
      } catch {
        setPr(null);
      }
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load execution.");
    }
  };

  useEffect(() => {
    if (executionId) void loadAll();
  }, [executionId]);

  const handleApprove = async () => {
    if (!approval || !decidedBy.trim()) return;
    if (!window.confirm("Confirm approval of this exact diff SHA-256?")) return;
    setBusy(true);
    setActionMsg(null);
    setError(null);
    try {
      const updated = await api.submitApproval(executionId, {
        decision: "approved",
        decided_by: decidedBy.trim(),
        comment: comment.trim() || undefined,
        expected_diff_sha256: approval.diff_sha256,
      });
      setApproval(updated);
      setActionMsg("Approval recorded.");
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Approval failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleReject = async () => {
    if (!decidedBy.trim()) return;
    if (!window.confirm("Confirm rejection? This will block PR creation.")) return;
    setBusy(true);
    setActionMsg(null);
    setError(null);
    try {
      const updated = await api.rejectTask(executionId, {
        decided_by: decidedBy.trim(),
        comment: comment.trim() || undefined,
      });
      setApproval(updated);
      setActionMsg("Execution rejected.");
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Rejection failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleCreatePR = async () => {
    if (!window.confirm("Push branch and open a draft GitHub Pull Request?")) return;
    setBusy(true);
    setActionMsg(null);
    setError(null);
    try {
      const created = await api.createPullRequest(executionId);
      setPr(created);
      setActionMsg(`Draft PR #${created.pr_number} created.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "PR creation failed.");
    } finally {
      setBusy(false);
    }
  };

  if (!task) {
    return (
      <div className="rounded-md border border-border bg-surface p-6 text-xs text-text-muted">
        {error || "Loading execution workspace..."}
      </div>
    );
  }

  const tabs: Array<{ id: Tab; label: string }> = [
    { id: "overview", label: "Overview & Plan" },
    { id: "diff", label: `Diff (${changes?.total_changes ?? 0})` },
    { id: "tests", label: `Tests (${testRuns.length})` },
    { id: "debug", label: `Debug (${debugHistory?.debug_attempt ?? 0})` },
    { id: "review", label: "Code Review" },
    { id: "approval", label: "Approval & PR" },
  ];

  const combinedDiff = changes?.changes.map((c) => c.unified_diff).filter(Boolean).join("\n") || "";

  return (
    <div className="space-y-5">
      <div className="rounded-md border border-border bg-surface p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2.5">
              <span className="font-mono text-sm font-semibold">{task.execution_id}</span>
              <StatusBadge status={task.status} />
              <span className="font-mono text-[10px] text-text-muted">stream: {connectionMode}</span>
            </div>
            <p className="mt-2 text-sm text-text-secondary">{task.issue_description}</p>
          </div>
          <div className="font-mono text-[11px] text-text-muted">
            Created {formatDate(task.created_at)}
          </div>
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          {WORKFLOW_NODES.map((node) => {
            const active = task.current_node === node;
            return (
              <span
                key={node}
                className={cn(
                  "rounded border px-2 py-1 font-mono text-[11px]",
                  active
                    ? "border-accent bg-accent/10 text-accent"
                    : "border-border bg-canvas text-text-muted"
                )}
              >
                {node}
              </span>
            );
          })}
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-400">
          {error}
        </div>
      )}
      {actionMsg && (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-400">
          {actionMsg}
        </div>
      )}

      <div className="flex flex-wrap gap-1 border-b border-border">
        {tabs.map((t) => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={cn(
              "border-b-2 px-3 py-2 text-xs font-medium transition-colors",
              tab === t.id
                ? "border-accent text-text-primary"
                : "border-transparent text-text-muted hover:text-text-secondary"
            )}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === "overview" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-md border border-border bg-surface p-4">
            <h3 className="mb-2 text-sm font-semibold">Issue Analysis</h3>
            {task.issue_analysis ? (
              <pre className="overflow-x-auto whitespace-pre-wrap font-mono text-xs text-text-secondary">
                {JSON.stringify(task.issue_analysis, null, 2)}
              </pre>
            ) : (
              <p className="text-xs text-text-muted">No issue analysis recorded.</p>
            )}
          </div>
          <div className="rounded-md border border-border bg-surface p-4">
            <h3 className="mb-2 text-sm font-semibold">Implementation Plan</h3>
            {task.implementation_plan ? (
              <pre className="overflow-x-auto whitespace-pre-wrap font-mono text-xs text-text-secondary">
                {JSON.stringify(task.implementation_plan, null, 2)}
              </pre>
            ) : (
              <p className="text-xs text-text-muted">No implementation plan recorded.</p>
            )}
          </div>
          {task.acceptance_criteria.length > 0 && (
            <div className="rounded-md border border-border bg-surface p-4 lg:col-span-2">
              <h3 className="mb-2 text-sm font-semibold">Acceptance Criteria</h3>
              <ul className="list-disc space-y-1 pl-5 text-xs text-text-secondary">
                {task.acceptance_criteria.map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {tab === "diff" && (
        <div className="space-y-4">
          <div className="rounded-md border border-border bg-surface p-4">
            <div className="mb-2 flex items-center justify-between">
              <h3 className="text-sm font-semibold">Changed Files</h3>
              <StatusBadge status={changes?.patch_status || "not_started"} />
            </div>
            {changes && changes.changes.length > 0 ? (
              <div className="space-y-1.5 font-mono text-xs">
                {changes.changes.map((ch) => (
                  <div key={ch.file_path} className="flex items-center justify-between rounded bg-canvas px-3 py-2">
                    <span className="text-text-primary">
                      {ch.operation.toUpperCase()} · {ch.file_path}
                    </span>
                    <StatusBadge status={ch.status} />
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-text-muted">No file changes recorded.</p>
            )}
          </div>
          <DiffViewer value={combinedDiff} height="440px" />
        </div>
      )}

      {tab === "tests" && (
        <div className="space-y-3">
          {testRuns.length === 0 ? (
            <div className="rounded-md border border-border bg-surface p-6 text-center text-xs text-text-muted">
              No sandbox test runs recorded.
            </div>
          ) : (
            testRuns.map((run) => (
              <div key={run.test_run_id} className="rounded-md border border-border bg-surface p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 font-mono text-xs">
                    <StatusBadge status={run.status} />
                    <span>{run.framework}</span>
                    <span className="text-text-muted">exit {run.exit_code ?? "—"}</span>
                    <span className="text-text-muted">{run.duration_ms.toFixed(0)} ms</span>
                  </div>
                  <span className="font-mono text-[11px] text-text-muted">
                    {formatDate(run.created_at)}
                  </span>
                </div>
                {run.failure_summary && (
                  <p className="mt-2 text-xs text-red-400">{run.failure_summary}</p>
                )}
                {run.stdout && (
                  <pre className="mt-2 max-h-48 overflow-auto rounded bg-canvas p-2.5 font-mono text-[11px] text-text-secondary">
                    {run.stdout}
                  </pre>
                )}
                {run.stderr && (
                  <pre className="mt-2 max-h-48 overflow-auto rounded bg-canvas p-2.5 font-mono text-[11px] text-red-300">
                    {run.stderr}
                  </pre>
                )}
              </div>
            ))
          )}
        </div>
      )}

      {tab === "debug" && (
        <div className="space-y-3">
          {!debugHistory || debugHistory.attempts.length === 0 ? (
            <div className="rounded-md border border-border bg-surface p-6 text-center text-xs text-text-muted">
              No debugging attempts recorded.
            </div>
          ) : (
            debugHistory.attempts.map((a) => (
              <div key={a.attempt_number} className="rounded-md border border-border bg-surface p-4">
                <div className="flex items-center justify-between font-mono text-xs">
                  <span>
                    Attempt #{a.attempt_number} · {a.failure_category}
                  </span>
                  <StatusBadge status={a.decision} />
                </div>
                <p className="mt-2 text-xs text-text-primary">{a.root_cause}</p>
                <p className="mt-1 text-xs text-text-muted">{a.corrective_plan}</p>
              </div>
            ))
          )}
        </div>
      )}

      {tab === "review" && (
        <div className="space-y-4">
          <div className="rounded-md border border-border bg-surface p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">Independent Code Review</h3>
              <StatusBadge status={review?.verdict || "pending"} />
            </div>
            <p className="mt-2 text-xs text-text-secondary">
              {review?.review?.summary || "No code review recorded yet."}
            </p>
          </div>
          {(review?.review?.findings || []).map((f, idx) => (
            <div key={idx} className="rounded-md border border-border bg-surface p-4">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold">{f.title}</span>
                <StatusBadge status={f.severity} />
              </div>
              {f.file_path && (
                <div className="mt-1 font-mono text-[11px] text-accent">
                  {f.file_path}
                  {f.line_number ? `:${f.line_number}` : ""}
                </div>
              )}
              <p className="mt-1.5 text-xs text-text-secondary">{f.explanation}</p>
              <p className="mt-1 text-xs text-text-muted">Suggestion: {f.suggested_correction}</p>
            </div>
          ))}
        </div>
      )}

      {tab === "approval" && approval && (
        <div className="space-y-4">
          <div className="rounded-md border border-border bg-surface p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">Human Approval Gate</h3>
              <StatusBadge status={approval.approval_status} />
            </div>
            <div className="mt-2 font-mono text-[11px] text-text-muted">
              Diff SHA-256: <span className="text-text-secondary">{approval.diff_sha256}</span>
            </div>
            {approval.blocking_reasons.length > 0 && (
              <div className="mt-3 rounded border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-300">
                <div className="font-semibold">Approval Blocked</div>
                <ul className="mt-1 list-disc pl-4">
                  {approval.blocking_reasons.map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
              </div>
            )}

            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              <input
                value={decidedBy}
                onChange={(e) => setDecidedBy(e.target.value)}
                placeholder="Operator name (required)"
                className="rounded-md border border-border bg-canvas px-3 py-2 text-xs text-text-primary focus:border-accent focus:outline-none"
              />
              <input
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="Optional review comment"
                className="rounded-md border border-border bg-canvas px-3 py-2 text-xs text-text-primary focus:border-accent focus:outline-none"
              />
            </div>

            <div className="mt-4 flex flex-wrap gap-2">
              <button
                onClick={handleApprove}
                disabled={busy || !approval.can_approve || !decidedBy.trim()}
                className="rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                Approve Diff
              </button>
              <button
                onClick={handleReject}
                disabled={busy || !decidedBy.trim()}
                className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-1.5 text-xs font-medium text-red-400 hover:bg-red-500/20 disabled:opacity-40"
              >
                Reject
              </button>
              <button
                onClick={handleCreatePR}
                disabled={busy || approval.approval_status !== "approved"}
                className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-600 disabled:opacity-40"
              >
                Create Draft PR
              </button>
            </div>
          </div>

          {pr && (
            <div className="rounded-md border border-border bg-surface p-4 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-semibold">Pull Request #{pr.pr_number ?? "—"}</span>
                <StatusBadge status={pr.status} />
              </div>
              <div className="mt-2 font-mono text-text-secondary">
                {pr.branch_name} → {pr.base_branch}
              </div>
              {pr.pr_url && (
                <a
                  href={pr.pr_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="mt-2 inline-block text-accent hover:underline"
                >
                  Open on GitHub
                </a>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
