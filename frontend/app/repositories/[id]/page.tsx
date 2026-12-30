"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, ApiError } from "@/lib/api";
import { formatBytes, formatDate } from "@/lib/utils";
import type { IndexStatusResponse, RepositoryDetail, SearchResultItem } from "@/types/api";

export default function RepositoryDetailPage() {
  const params = useParams<{ id: string }>();
  const repoId = Number(params.id);

  const [repo, setRepo] = useState<RepositoryDetail | null>(null);
  const [indexStatus, setIndexStatus] = useState<IndexStatusResponse | null>(null);
  const [indexing, setIndexing] = useState(false);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"hybrid" | "bm25" | "vector">("hybrid");
  const [results, setResults] = useState<SearchResultItem[]>([]);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    try {
      const [r, idx] = await Promise.all([api.getRepository(repoId), api.getIndexStatus(repoId)]);
      setRepo(r);
      setIndexStatus(idx);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load repository.");
    }
  };

  useEffect(() => {
    if (!Number.isNaN(repoId)) void load();
  }, [repoId]);

  const handleIndex = async (forceReindex: boolean) => {
    setIndexing(true);
    setError(null);
    try {
      const res = await api.indexRepository(repoId, forceReindex);
      setIndexStatus(res);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Indexing failed.");
    } finally {
      setIndexing(false);
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!query.trim()) return;
    setSearching(true);
    setError(null);
    try {
      const resp = await api.searchRepository(repoId, { query: query.trim(), mode, top_k: 10 });
      setResults(resp.results);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Search failed.");
    } finally {
      setSearching(false);
    }
  };

  if (!repo) {
    return (
      <div className="rounded-md border border-border bg-surface p-6 text-xs text-text-muted">
        {error || "Loading repository..."}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4 rounded-md border border-border bg-surface p-5">
        <div>
          <h2 className="font-mono text-lg font-semibold">
            {repo.owner}/{repo.name}
          </h2>
          <p className="mt-1 font-mono text-xs text-text-muted">{repo.url}</p>
          <div className="mt-3 flex flex-wrap gap-4 font-mono text-xs text-text-secondary">
            <span>Branch: {repo.default_branch || "main"}</span>
            <span>Files: {repo.total_files}</span>
            <span>Size: {formatBytes(repo.total_size_bytes)}</span>
            <span>Primary: {repo.primary_language || "Unknown"}</span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={indexStatus?.index_status || "not_indexed"} />
          <button
            onClick={() => handleIndex(false)}
            disabled={indexing}
            className="inline-flex items-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-600 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${indexing ? "animate-spin" : ""}`} />
            {indexing ? "Indexing..." : "Index"}
          </button>
          <button
            onClick={() => handleIndex(true)}
            disabled={indexing}
            className="rounded-md border border-border bg-panel px-3 py-1.5 text-xs text-text-secondary hover:text-text-primary disabled:opacity-50"
          >
            Force Rebuild
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-400">
          {error}
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <div className="rounded-md border border-border bg-surface p-4">
          <div className="mb-3 text-sm font-semibold">Languages</div>
          <div className="space-y-1.5 font-mono text-xs">
            {Object.entries(repo.languages).length === 0 ? (
              <div className="text-text-muted">No language statistics available.</div>
            ) : (
              Object.entries(repo.languages).map(([lang, count]) => (
                <div key={lang} className="flex items-center justify-between">
                  <span className="text-text-secondary">{lang}</span>
                  <span className="text-text-primary">{count}</span>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="rounded-md border border-border bg-surface p-4">
          <div className="mb-3 text-sm font-semibold">Index Metadata</div>
          <div className="space-y-1.5 font-mono text-xs text-text-secondary">
            <div>Indexed files: {indexStatus?.indexed_files_count ?? 0}</div>
            <div>Indexed chunks: {indexStatus?.indexed_chunks_count ?? 0}</div>
            <div>Provider: {indexStatus?.embedding_provider || "—"}</div>
            <div>Model: {indexStatus?.embedding_model || "—"}</div>
            <div>Last indexed: {formatDate(indexStatus?.last_indexed_at)}</div>
          </div>
        </div>
      </div>

      <div className="rounded-md border border-border bg-surface p-4">
        <div className="mb-3 text-sm font-semibold">Hybrid Code Search</div>
        <form onSubmit={handleSearch} className="flex flex-col gap-2 sm:flex-row">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search symbols, error handling, or behavior..."
            className="flex-1 rounded-md border border-border bg-canvas px-3 py-2 font-mono text-xs text-text-primary placeholder:text-text-muted focus:border-accent focus:outline-none"
          />
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as "hybrid" | "bm25" | "vector")}
            className="rounded-md border border-border bg-canvas px-3 py-2 font-mono text-xs text-text-primary"
          >
            <option value="hybrid">hybrid (RRF)</option>
            <option value="bm25">bm25</option>
            <option value="vector">vector</option>
          </select>
          <button
            type="submit"
            disabled={searching}
            className="inline-flex items-center justify-center gap-1.5 rounded-md bg-accent px-4 py-2 text-xs font-medium text-white hover:bg-blue-600 disabled:opacity-50"
          >
            <Search className="h-3.5 w-3.5" />
            Search
          </button>
        </form>

        <div className="mt-4 space-y-3">
          {results.map((r) => (
            <div key={r.chunk_id} className="rounded-md border border-border bg-canvas p-3">
              <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                <span className="text-accent">
                  {r.file_path}:{r.start_line}-{r.end_line}
                </span>
                <span className="text-text-muted">
                  {r.symbol_type} {r.symbol_name} · {r.retrieval_method} · score {r.score.toFixed(4)}
                </span>
              </div>
              <pre className="mt-2 overflow-x-auto font-mono text-[11px] leading-relaxed text-text-secondary">
                {r.source_code}
              </pre>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
