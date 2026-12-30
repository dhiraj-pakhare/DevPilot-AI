"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { FolderGit2, Plus, RefreshCw } from "lucide-react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, ApiError } from "@/lib/api";
import { formatBytes, formatDate } from "@/lib/utils";
import type { RepositorySummary } from "@/types/api";

export default function RepositoriesPage() {
  const [repos, setRepos] = useState<RepositorySummary[]>([]);
  const [url, setUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [connectError, setConnectError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    try {
      const data = await api.listRepositories();
      setRepos(data);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load repositories.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    setSubmitting(true);
    setConnectError(null);
    try {
      await api.connectRepository(url.trim());
      setUrl("");
      await load();
    } catch (err) {
      setConnectError(err instanceof ApiError ? err.detail : "Failed to connect repository.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-6">
      <form
        onSubmit={handleConnect}
        className="rounded-md border border-border bg-surface p-4"
      >
        <div className="mb-2 text-sm font-semibold">Connect Public GitHub Repository</div>
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            type="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://github.com/owner/repository"
            required
            className="flex-1 rounded-md border border-border bg-canvas px-3 py-2 font-mono text-xs text-text-primary placeholder:text-text-muted focus:border-accent focus:outline-none"
          />
          <button
            type="submit"
            disabled={submitting}
            className="inline-flex items-center justify-center gap-1.5 rounded-md bg-accent px-4 py-2 text-xs font-medium text-white hover:bg-blue-600 disabled:opacity-50"
          >
            {submitting ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
            {submitting ? "Cloning..." : "Connect"}
          </button>
        </div>
        {connectError && <p className="mt-2 text-xs text-red-400">{connectError}</p>}
      </form>

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-4 text-xs text-red-400">
          {error}
        </div>
      )}

      {loading ? (
        <div className="h-40 animate-pulse rounded-md border border-border bg-surface" />
      ) : repos.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-border bg-surface py-14 text-center">
          <FolderGit2 className="h-8 w-8 text-text-muted" />
          <div className="mt-2 text-sm font-medium">No repositories connected</div>
          <p className="mt-1 text-xs text-text-muted">Connect a public GitHub repository URL above to begin.</p>
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {repos.map((repo) => (
            <Link
              key={repo.id}
              href={`/repositories/${repo.id}`}
              className="rounded-md border border-border bg-surface p-4 transition-colors hover:border-accent/60"
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-mono text-sm font-semibold text-text-primary">
                    {repo.owner}/{repo.name}
                  </div>
                  <div className="mt-0.5 text-[11px] text-text-muted">{repo.default_branch || "main"}</div>
                </div>
                <StatusBadge status={repo.status} />
              </div>

              <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-text-secondary">
                <span>{repo.primary_language || "Unknown"}</span>
                <span>{repo.total_files} files</span>
                <span>{formatBytes(repo.total_size_bytes)}</span>
                <span>{formatDate(repo.created_at)}</span>
              </div>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
