"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Play, RefreshCw } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import type { RepositorySummary } from "@/types/api";

export default function TasksPage() {
  const router = useRouter();
  const [repos, setRepos] = useState<RepositorySummary[]>([]);
  const [repositoryId, setRepositoryId] = useState<string>("");
  const [issue, setIssue] = useState("");
  const [includeDeveloper, setIncludeDeveloper] = useState(true);
  const [includeTestRunner, setIncludeTestRunner] = useState(true);
  const [includeDebugReview, setIncludeDebugReview] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listRepositories()
      .then((list) => {
        setRepos(list);
        if (list.length > 0) setRepositoryId(String(list[0].id));
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.detail : "Failed to load repositories.");
      });
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!repositoryId || !issue.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const resp = await api.createTask({
        repository_id: Number(repositoryId),
        issue_description: issue.trim(),
        include_developer: includeDeveloper,
        include_test_runner: includeDeveloper && includeTestRunner,
        include_debug_review: includeDeveloper && includeTestRunner && includeDebugReview,
      });
      router.push(`/executions/${resp.execution_id}`);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to submit task.");
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div className="rounded-md border border-border bg-surface p-5">
        <h2 className="text-sm font-semibold">New Engineering Task</h2>
        <p className="mt-1 text-xs text-text-muted">
          Submit a repository and issue description to run the controlled LangGraph engineering workflow.
        </p>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <div>
            <label className="mb-1.5 block text-xs font-medium text-text-secondary">
              Repository
            </label>
            <select
              value={repositoryId}
              onChange={(e) => setRepositoryId(e.target.value)}
              required
              className="w-full rounded-md border border-border bg-canvas px-3 py-2 font-mono text-xs text-text-primary focus:border-accent focus:outline-none"
            >
              {repos.length === 0 ? (
                <option value="">No repositories connected</option>
              ) : (
                repos.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.owner}/{r.name} ({r.primary_language || "Unknown"})
                  </option>
                ))
              )}
            </select>
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-medium text-text-secondary">
              Issue Description
            </label>
            <textarea
              value={issue}
              onChange={(e) => setIssue(e.target.value)}
              required
              minLength={5}
              rows={5}
              placeholder="The authentication API returns a 500 error when invalid credentials are submitted. Investigate the problem, fix the code, and write tests."
              className="w-full rounded-md border border-border bg-canvas px-3 py-2 text-xs text-text-primary placeholder:text-text-muted focus:border-accent focus:outline-none"
            />
          </div>

          <div className="rounded-md border border-border bg-canvas p-3.5">
            <div className="mb-2 text-xs font-medium text-text-secondary">Workflow Configuration</div>
            <div className="space-y-2 text-xs text-text-secondary">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={includeDeveloper}
                  onChange={(e) => setIncludeDeveloper(e.target.checked)}
                  className="rounded border-border"
                />
                <span>Include Developer Agent (isolated workspace edits)</span>
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={includeDeveloper && includeTestRunner}
                  disabled={!includeDeveloper}
                  onChange={(e) => setIncludeTestRunner(e.target.checked)}
                  className="rounded border-border"
                />
                <span>Include Docker Test Runner (allowlisted tests, network disabled)</span>
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={includeDeveloper && includeTestRunner && includeDebugReview}
                  disabled={!includeDeveloper || !includeTestRunner}
                  onChange={(e) => setIncludeDebugReview(e.target.checked)}
                  className="rounded border-border"
                />
                <span>Include Debugger (bounded retry) & Independent Code Reviewer</span>
              </label>
            </div>
          </div>

          {error && (
            <div className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-400">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || repos.length === 0}
            className="inline-flex items-center gap-2 rounded-md bg-accent px-4 py-2 text-xs font-medium text-white hover:bg-blue-600 disabled:opacity-50"
          >
            {submitting ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
            {submitting ? "Running Workflow..." : "Start Task"}
          </button>
        </form>
      </div>
    </div>
  );
}
