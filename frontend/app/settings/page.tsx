"use client";

import { useEffect, useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { api, ApiError } from "@/lib/api";
import type { HealthResponse, LLMHealthResponse } from "@/types/api";

export default function SettingsPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [llm, setLlm] = useState<LLMHealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([api.health(), api.llmHealth()])
      .then(([h, l]) => {
        setHealth(h);
        setLlm(l);
      })
      .catch((err) => setError(err instanceof ApiError ? err.detail : "Backend unreachable."));
  }, []);

  return (
    <div className="space-y-4">
      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 p-4 text-xs text-red-400">
          {error}
        </div>
      )}

      <div className="rounded-md border border-border bg-surface p-5">
        <h2 className="text-sm font-semibold">Backend Runtime</h2>
        {health ? (
          <div className="mt-3 grid gap-2 font-mono text-xs text-text-secondary sm:grid-cols-2">
            <div>Service: {health.service}</div>
            <div>Version: {health.version}</div>
            <div>Environment: {health.environment}</div>
            <div>Python: {health.python_version}</div>
            <div>Platform: {health.platform}</div>
            <div>
              CLIs: git={String(health.tools.git)} docker={String(health.tools.docker)} ollama={String(health.tools.ollama)}
            </div>
          </div>
        ) : (
          <p className="mt-2 text-xs text-text-muted">Unavailable</p>
        )}
      </div>

      <div className="rounded-md border border-border bg-surface p-5">
        <h2 className="text-sm font-semibold">LLM Providers</h2>
        <p className="mt-1 text-xs text-text-muted">
          API keys and tokens are strictly server-side and never exposed to the browser.
        </p>
        <div className="mt-4 space-y-3">
          {(llm?.providers || []).map((p) => (
            <div key={p.provider} className="rounded-md border border-border bg-canvas p-3">
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs font-semibold">
                  {p.provider} · {p.selected_model}
                </span>
                <StatusBadge status={p.status} />
              </div>
              {p.detail && <p className="mt-1.5 text-xs text-text-muted">{p.detail}</p>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
