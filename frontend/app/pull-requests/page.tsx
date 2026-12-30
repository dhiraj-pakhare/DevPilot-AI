"use client";

import { useEffect, useState } from "react";
import { ExternalLink, GitPullRequest } from "lucide-react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/utils";
import type { PullRequestItem } from "@/types/api";

export default function PullRequestsPage() {
  const [prs, setPrs] = useState<PullRequestItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listPRs()
      .then(setPrs)
      .catch((err) => setError(err instanceof ApiError ? err.detail : "Failed to load pull requests."))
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

  if (prs.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-border bg-surface py-14 text-center">
        <GitPullRequest className="h-8 w-8 text-text-muted" />
        <div className="mt-2 text-sm font-medium">No pull requests created</div>
        <p className="mt-1 text-xs text-text-muted">Approved executions appear here after PR creation.</p>
      </div>
    );
  }

  return (
    <div className="rounded-md border border-border bg-surface p-4">
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-border text-text-muted">
            <tr>
              <th className="py-2 pr-4 font-medium">PR</th>
              <th className="py-2 pr-4 font-medium">Branch</th>
              <th className="py-2 pr-4 font-medium">Commit</th>
              <th className="py-2 pr-4 font-medium">Status</th>
              <th className="py-2 pr-4 font-medium">Created</th>
              <th className="py-2 font-medium">Link</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {prs.map((pr) => (
              <tr key={pr.id}>
                <td className="py-2.5 pr-4 font-mono">
                  #{pr.pr_number ?? "—"} {pr.is_draft ? "(draft)" : ""}
                </td>
                <td className="py-2.5 pr-4 font-mono text-text-secondary">
                  {pr.branch_name} → {pr.base_branch}
                </td>
                <td className="py-2.5 pr-4 font-mono text-text-muted">
                  {pr.commit_sha ? pr.commit_sha.slice(0, 8) : "—"}
                </td>
                <td className="py-2.5 pr-4">
                  <StatusBadge status={pr.status} />
                </td>
                <td className="py-2.5 pr-4 text-text-muted">{formatDate(pr.created_at)}</td>
                <td className="py-2.5">
                  {pr.pr_url ? (
                    <a
                      href={pr.pr_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 text-accent hover:underline"
                    >
                      GitHub <ExternalLink className="h-3 w-3" />
                    </a>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
