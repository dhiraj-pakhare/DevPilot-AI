"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/utils";
import type { TaskDetail } from "@/types/api";

export default function ExecutionsPage() {
  const [tasks, setTasks] = useState<TaskDetail[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listTasks()
      .then(setTasks)
      .catch((err) => setError(err instanceof ApiError ? err.detail : "Failed to load executions."))
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return <div className="h-40 animate-pulse rounded-md border border-border bg-surface" />;
  }

  if (error) {
    return (
      <div className="rounded-md border border-red-500/30 bg-red-500/10 p-4 text-xs text-red-400">
        {error}
      </div>
    );
  }

  return (
    <div className="rounded-md border border-border bg-surface p-4">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-semibold">All Executions</h2>
        <Link href="/tasks" className="text-xs text-accent hover:underline">
          New Task
        </Link>
      </div>
      {tasks.length === 0 ? (
        <div className="py-10 text-center text-xs text-text-muted">No executions recorded yet.</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-border text-text-muted">
              <tr>
                <th className="py-2 pr-4 font-medium">Execution ID</th>
                <th className="py-2 pr-4 font-medium">Issue</th>
                <th className="py-2 pr-4 font-medium">Status</th>
                <th className="py-2 pr-4 font-medium">Tests</th>
                <th className="py-2 pr-4 font-medium">Node</th>
                <th className="py-2 font-medium">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {tasks.map((t) => (
                <tr key={t.execution_id} className="hover:bg-panel/40">
                  <td className="py-2.5 pr-4 font-mono">
                    <Link href={`/executions/${t.execution_id}`} className="text-accent hover:underline">
                      {t.execution_id.slice(0, 8)}
                    </Link>
                  </td>
                  <td className="max-w-md truncate py-2.5 pr-4 text-text-secondary">
                    {t.issue_description}
                  </td>
                  <td className="py-2.5 pr-4">
                    <StatusBadge status={t.status} />
                  </td>
                  <td className="py-2.5 pr-4">
                    <StatusBadge status={t.test_status} />
                  </td>
                  <td className="py-2.5 pr-4 font-mono text-text-muted">{t.current_node || "—"}</td>
                  <td className="py-2.5 text-text-muted">{formatDate(t.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
