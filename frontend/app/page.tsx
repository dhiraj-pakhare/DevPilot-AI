"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { ArrowRight, FolderGit2, GitPullRequest, ListTodo, ShieldAlert } from "lucide-react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/utils";
import type { MetricsResponse, PullRequestItem, RepositorySummary, TaskDetail } from "@/types/api";

export default function DashboardPage() {
  const [repos, setRepos] = useState<RepositorySummary[]>([]);
  const [tasks, setTasks] = useState<TaskDetail[]>([]);
  const [prs, setPrs] = useState<PullRequestItem[]>([]);
  const [obsMetrics, setObsMetrics] = useState<MetricsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([api.listRepositories(), api.listTasks(), api.listPRs(), api.metrics()])
      .then(([r, t, p, m]) => {
        if (!active) return;
        setRepos(r);
        setTasks(t);
        setPrs(p);
        setObsMetrics(m);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof ApiError ? err.detail : "Unable to load dashboard data.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading) {
    return (
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-md border border-border bg-surface" />
          ))}
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-md border border-red-500/30 bg-red-500/10 p-5">
        <div className="text-sm font-medium text-red-400">Backend Unavailable</div>
        <p className="mt-1 text-sm text-text-secondary">{error}</p>
        <p className="mt-2 font-mono text-xs text-text-muted">
          Start the FastAPI backend on port 8000 and refresh this page. No fabricated metrics are displayed.
        </p>
      </div>
    );
  }

  const completed = tasks.filter((t) => t.status === "completed").length;
  const failed = tasks.filter((t) => t.status === "failed" || t.status === "blocked").length;
  const pendingApprovals = tasks.filter(
    (t) => t.status === "completed" || t.status === "needs_review"
  ).length;

  const statusCounts = tasks.reduce<Record<string, number>>((acc, task) => {
    acc[task.status] = (acc[task.status] || 0) + 1;
    return acc;
  }, {});
  const chartData = Object.entries(statusCounts).map(([status, count]) => ({ status, count }));

  const metrics = [
    { label: "Repositories", value: repos.length, icon: FolderGit2 },
    { label: "Total Tasks", value: tasks.length, icon: ListTodo },
    { label: "Completed", value: completed, icon: ListTodo },
    { label: "Failed / Blocked", value: failed, icon: ShieldAlert },
    { label: "Review / Approval Queue", value: pendingApprovals, icon: ShieldAlert },
    { label: "Pull Requests", value: prs.length, icon: GitPullRequest },
  ];

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {metrics.map(({ label, value, icon: Icon }) => (
          <div
            key={label}
            className="rounded-md border border-border bg-surface p-4"
          >
            <div className="flex items-center justify-between text-text-muted">
              <span className="text-xs font-medium">{label}</span>
              <Icon className="h-4 w-4" />
            </div>
            <div className="mt-2 font-mono text-2xl font-semibold tracking-tight text-text-primary">
              {value}
            </div>
          </div>
        ))}
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="rounded-md border border-border bg-surface p-4 lg:col-span-2">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold">Execution Status Distribution</h2>
            <span className="font-mono text-xs text-text-muted">{tasks.length} total</span>
          </div>
          {chartData.length === 0 ? (
            <div className="flex h-56 items-center justify-center rounded border border-dashed border-border text-xs text-text-muted">
              No executions yet. Submit a task to populate analytics.
            </div>
          ) : (
            <div className="h-56 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData}>
                  <CartesianGrid stroke="#25252b" strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="status" tick={{ fill: "#a1a1aa", fontSize: 11 }} axisLine={false} tickLine={false} />
                  <YAxis allowDecimals={false} tick={{ fill: "#a1a1aa", fontSize: 11 }} axisLine={false} tickLine={false} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#16161a",
                      border: "1px solid #25252b",
                      borderRadius: "6px",
                      color: "#f4f4f5",
                      fontSize: "12px",
                    }}
                  />
                  <Bar dataKey="count" fill="#3b82f6" radius={[3, 3, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        <div className="rounded-md border border-border bg-surface p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold">Recent Repositories</h2>
            <Link href="/repositories" className="text-xs text-accent hover:underline">
              View all
            </Link>
          </div>
          {repos.length === 0 ? (
            <div className="py-8 text-center text-xs text-text-muted">
              No repositories connected yet.
            </div>
          ) : (
            <div className="divide-y divide-border">
              {repos.slice(0, 5).map((repo) => (
                <Link
                  key={repo.id}
                  href={`/repositories/${repo.id}`}
                  className="flex items-center justify-between py-2.5 text-sm hover:text-accent"
                >
                  <div className="min-w-0">
                    <div className="truncate font-mono text-xs text-text-primary">
                      {repo.owner}/{repo.name}
                    </div>
                    <div className="text-[11px] text-text-muted">
                      {repo.primary_language || "Unknown"} · {repo.total_files} files
                    </div>
                  </div>
                  <ArrowRight className="h-3.5 w-3.5 shrink-0 text-text-muted" />
                </Link>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="rounded-md border border-border bg-surface p-4">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold">Observability & Benchmark Summary</h2>
          <span className="font-mono text-[11px] text-text-muted">
            benchmark: {obsMetrics?.benchmark_status || "not_run"}
          </span>
        </div>
        <div className="grid gap-3 font-mono text-xs sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded border border-border bg-canvas p-3">
            <div className="text-[11px] text-text-muted">Avg Duration</div>
            <div className="mt-1 text-text-primary">
              {obsMetrics?.avg_execution_duration_ms != null
                ? `${obsMetrics.avg_execution_duration_ms.toFixed(0)} ms`
                : "Unavailable"}
            </div>
          </div>
          <div className="rounded border border-border bg-canvas p-3">
            <div className="text-[11px] text-text-muted">Debug Attempts</div>
            <div className="mt-1 text-text-primary">{obsMetrics?.total_debug_attempts ?? 0}</div>
          </div>
          <div className="rounded border border-border bg-canvas p-3">
            <div className="text-[11px] text-text-muted">Tokens Consumed</div>
            <div className="mt-1 text-text-primary">{obsMetrics?.total_tokens_consumed ?? 0}</div>
          </div>
          <div className="rounded border border-border bg-canvas p-3">
            <div className="text-[11px] text-text-muted">Total Test Runs</div>
            <div className="mt-1 text-text-primary">{obsMetrics?.total_test_runs ?? 0}</div>
          </div>
        </div>
      </div>

      <div className="rounded-md border border-border bg-surface p-4">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold">Recent Executions</h2>
          <Link href="/executions" className="text-xs text-accent hover:underline">
            View all
          </Link>
        </div>
        {tasks.length === 0 ? (
          <div className="py-8 text-center text-xs text-text-muted">
            No task executions recorded yet.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-border text-text-muted">
                <tr>
                  <th className="py-2 pr-4 font-medium">Execution</th>
                  <th className="py-2 pr-4 font-medium">Issue</th>
                  <th className="py-2 pr-4 font-medium">Status</th>
                  <th className="py-2 pr-4 font-medium">Node</th>
                  <th className="py-2 font-medium">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {tasks.slice(0, 8).map((task) => (
                  <tr key={task.execution_id} className="hover:bg-panel/40">
                    <td className="py-2.5 pr-4 font-mono">
                      <Link href={`/executions/${task.execution_id}`} className="text-accent hover:underline">
                        {task.execution_id.slice(0, 8)}
                      </Link>
                    </td>
                    <td className="max-w-md truncate py-2.5 pr-4 text-text-secondary">
                      {task.issue_description}
                    </td>
                    <td className="py-2.5 pr-4">
                      <StatusBadge status={task.status} />
                    </td>
                    <td className="py-2.5 pr-4 font-mono text-text-muted">{task.current_node || "—"}</td>
                    <td className="py-2.5 text-text-muted">{formatDate(task.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
